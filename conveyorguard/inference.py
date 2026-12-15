"""ConveyorGuard's trained belt crop, classifier, Grad-CAM and debounce.

Extracted from ConveyorGuard's config, data, models and pipeline modules.
No training, asset downloads, cloud calls or controller I/O.
"""
from collections import deque

import cv2
import numpy as np
import torch
import torch.nn as nn
from PIL import Image
from torchvision import models as tvm

CROP_W, CROP_H = 1280, 544
IMG_H, IMG_W = 160, 384
IMAGENET_MEAN = (0.485, 0.456, 0.406)
IMAGENET_STD = (0.229, 0.224, 0.225)


def get_device():
    if torch.backends.mps.is_available():
        return torch.device('mps')
    if torch.cuda.is_available():
        return torch.device('cuda')
    return torch.device('cpu')


def center_window(im):
    a = np.asarray(im.convert('RGB'))
    h, w = a.shape[:2]
    pad_h, pad_w = max(0, (CROP_H - h + 1) // 2), max(0, (CROP_W - w + 1) // 2)
    if pad_h or pad_w:
        a = np.pad(a, ((pad_h, pad_h), (pad_w, pad_w), (0, 0)), mode='reflect')
        h, w = a.shape[:2]
    y0, x0 = (h - CROP_H) // 2, (w - CROP_W) // 2
    win = Image.fromarray(a[y0:y0 + CROP_H, x0:x0 + CROP_W])
    return win.resize((IMG_W, IMG_H), Image.Resampling.BILINEAR)


def build_model(arch):
    if arch == 'mobilenet_v3_large':
        model = tvm.mobilenet_v3_large(weights=None)
    elif arch == 'efficientnet_b0':
        model = tvm.efficientnet_b0(weights=None)
    elif arch == 'resnet50':
        model = tvm.resnet50(weights=None)
        model.fc = nn.Linear(model.fc.in_features, 1)
        return model
    elif arch == 'convnext_tiny':
        model = tvm.convnext_tiny(weights=None)
    else:
        raise ValueError(f'Unsupported ConveyorGuard architecture: {arch}')
    model.classifier[-1] = nn.Linear(model.classifier[-1].in_features, 1)
    return model


class Normalizer(nn.Module):
    def __init__(self):
        super().__init__()
        self.register_buffer('mean', torch.tensor(IMAGENET_MEAN).view(1, 3, 1, 1))
        self.register_buffer('std', torch.tensor(IMAGENET_STD).view(1, 3, 1, 1))

    def forward(self, x_u8):
        return (x_u8.permute(0, 3, 1, 2).float() / 255.0 - self.mean) / self.std


class Classifier(nn.Module):
    def __init__(self, arch):
        super().__init__()
        self.norm = Normalizer()
        self.net = build_model(arch)

    def forward(self, x_u8):
        return self.net(self.norm(x_u8)).squeeze(1)


class BeltROI:
    # A fixed camera does not need the belt re-detected on every frame.
    refresh_every, _age = 1, 0

    def __init__(self, weights):
        from ultralytics import YOLO

        self.model = YOLO(str(weights))
        self.last_box = None

    def crop(self, bgr):
        h, w = bgr.shape[:2]
        if self.last_box is not None and self._age + 1 < self.refresh_every and self.last_box[2] <= w \
                and self.last_box[3] <= h:
            self._age += 1
            x1, y1, x2, y2 = self.last_box
            return bgr[y1:y2, x1:x2]
        self._age = 0
        res = self.model.predict(bgr, imgsz=416, verbose=False, conf=0.25, device='cpu')[0]
        self.last_box = None
        if len(res.boxes):
            x1, y1, x2, y2 = res.boxes.xyxy[int(res.boxes.conf.argmax())].cpu().numpy().astype(int)
            self.last_box = (max(0, int(x1)), max(0, int(y1)), min(w, int(x2)), min(h, int(y2)))
        if self.last_box is None:
            return bgr
        x1, y1, x2, y2 = self.last_box
        return bgr[y1:y2, x1:x2]


class AnomalyEngine:
    def __init__(self, arch, weights, device):
        self.arch, self.device = arch, device
        self.model = Classifier(arch)
        self.model.load_state_dict(torch.load(weights, map_location='cpu', weights_only=True)['model'])
        self.model.eval().to(device)

    @torch.no_grad()
    def score(self, bgr):
        rgb = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
        window = np.array(center_window(rgb))
        return float(torch.sigmoid(self.model(torch.from_numpy(window)[None].to(self.device))).item()), window

    def gradcam(self, window):
        feats, grads = [], []
        net = self.model.net
        layer = net.layer4 if self.arch == 'resnet50' else net.features[-1]

        def tap(_module, _inputs, output):
            feats.append(output)
            output.register_hook(grads.append)

        handle = layer.register_forward_hook(tap)
        try:
            with torch.enable_grad():
                self.model.zero_grad()
                self.model(torch.from_numpy(window)[None].to(self.device)).sum().backward()
        finally:
            handle.remove()
        cam = torch.relu((grads[0].mean((2, 3), keepdim=True) * feats[0]).sum(1, keepdim=True))
        cam = nn.functional.interpolate(cam, size=(IMG_H, IMG_W), mode='bilinear', align_corners=False)[0, 0]
        cam = cam - cam.min()
        return (cam / cam.max().clamp(min=1e-6)).detach().cpu().numpy()


def overlay_cam(window, cam):
    heat = cv2.applyColorMap((cam * 255).astype(np.uint8), cv2.COLORMAP_JET)[:, :, ::-1]
    out = (window * 0.55 + heat * 0.45).astype(np.uint8)
    return out


class Debouncer:
    def __init__(self, thr_on, thr_off, k=3, n=5, clear_after=8):
        if not (0 <= thr_off <= thr_on <= 1 and 1 <= k <= n and clear_after >= 1):
            raise ValueError('Invalid ConveyorGuard threshold or debounce settings')
        self.thr_on, self.thr_off = thr_on, thr_off
        self.k, self.clear_after = k, clear_after
        self.active, self._clean = False, 0
        self._hist = deque(maxlen=n)

    def update(self, score):
        self._hist.append(score >= self.thr_on)
        if not self.active:
            if sum(self._hist) >= self.k:
                self.active, self._clean = True, 0
                return 'raise'
        else:
            self._clean = self._clean + 1 if score < self.thr_off else 0
            if self._clean >= self.clear_after:
                self.active = False
                self._hist.clear()
                return 'clear'
        return None
