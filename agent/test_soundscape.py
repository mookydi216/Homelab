import numpy as np
import pytest

import soundscape as sc


@pytest.mark.parametrize("kind", sc.KINDS)
def test_each_kind_renders_a_loop_safe_clip(kind):
    x = sc.render(kind, seconds=4, rate=8000)
    assert x.dtype == np.int16 and len(x) == 32000 and np.max(np.abs(x)) > 1000
    assert abs(int(x[0]) - int(x[-1])) < 20000                  # no hard jump at the loop point


def test_deterministic_and_wav():
    a, b = sc.render("rain", 2, 8000, seed=3), sc.render("rain", 2, 8000, seed=3)
    assert np.array_equal(a, b)
    w = sc.wav_bytes(a, 8000)
    assert w[:4] == b"RIFF" and len(w) == 44 + len(a) * 2
    with pytest.raises(ValueError):
        sc.render("nope")
