#!/usr/bin/env python3
# SIMD Neural Network Benchmark - Python reference
#
# A dense 256 -> 256 -> 256 -> 64 feed-forward network matching the Threadon
# and C++ implementations.  The fast path uses NumPy float32 matmuls; the pure
# Python fallback keeps the benchmark runnable without NumPy.

import struct

N = 256
H = 256
O = 64
ITERS = 500


def _f32(x):
    return struct.unpack("f", struct.pack("f", x))[0]


def _numpy_reference():
    import numpy as np

    w1 = np.full((H, N), np.float32(0.5), dtype=np.float32)
    w2 = np.full((H, H), np.float32(0.5), dtype=np.float32)
    w3 = np.full((O, H), np.float32(0.5), dtype=np.float32)
    x = np.ones(N, dtype=np.float32)
    checksum = np.float32(0.0)
    for _ in range(ITERS):
        h1 = w1 @ x
        h1 = np.maximum(h1 + np.float32(0.25), np.float32(0.0))
        h1 = h1.astype(np.float32)
        h2 = w2 @ h1
        h2 = np.maximum(h2 + np.float32(0.5), np.float32(0.0))
        h2 = h2.astype(np.float32)
        out = (w3 @ h2) + np.float32(1.0)
        for value in out:
            checksum = np.float32(checksum + value)
    return float(checksum)


def _pure_python_reference():
    w1 = [_f32(0.5)] * (H * N)
    w2 = [_f32(0.5)] * (H * H)
    w3 = [_f32(0.5)] * (O * H)
    x = [_f32(1.0)] * N
    h1 = [_f32(0.0)] * H
    h2 = [_f32(0.0)] * H
    checksum = _f32(0.0)
    for _ in range(ITERS):
        for i in range(H):
            s = _f32(0.0)
            base = i * N
            for k in range(N):
                s = _f32(s + _f32(w1[base + k] * x[k]))
            s = _f32(s + _f32(0.25))
            h1[i] = _f32(0.0) if s < _f32(0.0) else s
        for i in range(H):
            s = _f32(0.0)
            base = i * H
            for k in range(H):
                s = _f32(s + _f32(w2[base + k] * h1[k]))
            s = _f32(s + _f32(0.5))
            h2[i] = _f32(0.0) if s < _f32(0.0) else s
        for i in range(O):
            s = _f32(0.0)
            base = i * H
            for k in range(H):
                s = _f32(s + _f32(w3[base + k] * h2[k]))
            checksum = _f32(checksum + _f32(s + _f32(1.0)))
    return checksum


def main():
    try:
        checksum = _numpy_reference()
    except ImportError:
        checksum = _pure_python_reference()
    print("%f" % float(checksum))


if __name__ == "__main__":
    main()
