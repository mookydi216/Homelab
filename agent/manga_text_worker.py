"""Runs in its own Python folder (~/.venvs/homelab-ocr). One chapter path (JSON) per line in, {"pages": [[line, ...], ...]} out."""
import io
import json
import logging
import sys
import zipfile

sys.path.insert(0, __file__.rsplit("/", 1)[0])
real = sys.stdout
sys.stdout = sys.stderr                     # whatever the library prints must not mix with the answers
logging.disable(50)
import numpy as np                          # noqa: E402
from PIL import Image                       # noqa: E402
from rapidocr import RapidOCR               # noqa: E402

from manga_text_pages import pages_of       # noqa: E402

engine = RapidOCR(params={"EngineConfig.onnxruntime.intra_op_num_threads": 3, "Global.use_cls": False})


def read(path: str) -> list:
    out = []
    with zipfile.ZipFile(path) as z:
        for n in pages_of(z.namelist()):
            words: list = []
            try:
                im = Image.open(io.BytesIO(z.read(n))).convert("RGB")
                if im.width > 1200:
                    im = im.resize((1200, round(im.height * 1200 / im.width)))
                step = 2000                                     # long strips are read in pieces that overlap a little
                for top in range(0, max(1, im.height - 150), step - 150):
                    r = engine(np.asarray(im.crop((0, top, im.width, min(im.height, top + step)))))
                    words += [t for t, s in zip(r.txts or [], r.scores or []) if s > .6]
            except Exception:                                   # noqa: BLE001 - one bad page must not lose the chapter
                pass
            out.append(words)
    return out


for line in sys.stdin:
    try:
        ans = {"pages": read(json.loads(line))}
    except Exception as e:                                      # noqa: BLE001
        ans = {"error": str(e)[:200]}
    real.write(json.dumps(ans) + "\n")
    real.flush()
