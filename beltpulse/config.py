from pathlib import Path
import json
ROOT=Path(__file__).resolve().parents[1]
def load():
    cfg=json.loads((ROOT/'config/demo.json').read_text())
    belts={x['id']:x for x in json.loads((ROOT/'config/conveyors.json').read_text())}
    return cfg,belts
