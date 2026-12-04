#!/usr/bin/env python3
# SIMD Neural Network Benchmark - Python reference using numpy float32
# Matches the Threadon SIMDMatrix version algorithm exactly (64 -> 64 -> 64 -> 16).

try:
    import numpy as np
    HAS_NUMPY = True
except ImportError:
    HAS_NUMPY = False
    print("numpy not available, using pure Python fallback")

INPUT_SIZE = 64
HIDDEN_SIZE = 64
OUTPUT_SIZE = 16
CHUNKS = INPUT_SIZE // 8
HIDDEN_CHUNKS = HIDDEN_SIZE // 8

if HAS_NUMPY:
    # Use float32 arrays to match Threadon exactly
    w1 = np.full(HIDDEN_SIZE * CHUNKS * 8, 0.5, dtype=np.float32)
    w2 = np.full(HIDDEN_SIZE * HIDDEN_CHUNKS * 8, 0.5, dtype=np.float32)
    w3 = np.full(OUTPUT_SIZE * HIDDEN_CHUNKS * 8, 0.5, dtype=np.float32)
    x0 = np.full(CHUNKS * 8, 1.0, dtype=np.float32)
    
    checksum = np.float32(0.0)
    
    for _ in range(500):
        # Layer 1 -> hidden1
        hidden1 = np.zeros(HIDDEN_CHUNKS * 8, dtype=np.float32)
        row = 0
        for i in range(0, HIDDEN_SIZE, 8):
            for j in range(8):
                acc0 = np.zeros(8, dtype=np.float32)
                acc1 = np.zeros(8, dtype=np.float32)
                acc2 = np.zeros(8, dtype=np.float32)
                acc3 = np.zeros(8, dtype=np.float32)
                for c in range(0, CHUNKS, 4):
                    for k in range(8):
                        acc0[k] += w1[((i + j) * CHUNKS + c) * 8 + k] * x0[c * 8 + k]
                        acc1[k] += w1[((i + j) * CHUNKS + c + 1) * 8 + k] * x0[(c + 1) * 8 + k]
                        acc2[k] += w1[((i + j) * CHUNKS + c + 2) * 8 + k] * x0[(c + 2) * 8 + k]
                        acc3[k] += w1[((i + j) * CHUNKS + c + 3) * 8 + k] * x0[(c + 3) * 8 + k]
                v = np.float32(0.0)
                for k in range(8):
                    v += acc0[k] + acc1[k] + acc2[k] + acc3[k]
                v += np.float32(0.25)
                if v < np.float32(0.0):
                    v = np.float32(0.0)
                hidden1[row * 8 + j] = v
            row += 1

        # Layer 2 -> hidden2
        hidden2 = np.zeros(HIDDEN_CHUNKS * 8, dtype=np.float32)
        row = 0
        for i in range(0, HIDDEN_SIZE, 8):
            for j in range(8):
                b0 = np.zeros(8, dtype=np.float32)
                b1 = np.zeros(8, dtype=np.float32)
                b2 = np.zeros(8, dtype=np.float32)
                b3 = np.zeros(8, dtype=np.float32)
                for c in range(0, HIDDEN_CHUNKS, 4):
                    for k in range(8):
                        b0[k] += w2[((i + j) * HIDDEN_CHUNKS + c) * 8 + k] * hidden1[c * 8 + k]
                        b1[k] += w2[((i + j) * HIDDEN_CHUNKS + c + 1) * 8 + k] * hidden1[(c + 1) * 8 + k]
                        b2[k] += w2[((i + j) * HIDDEN_CHUNKS + c + 2) * 8 + k] * hidden1[(c + 2) * 8 + k]
                        b3[k] += w2[((i + j) * HIDDEN_CHUNKS + c + 3) * 8 + k] * hidden1[(c + 3) * 8 + k]
                v = np.float32(0.0)
                for k in range(8):
                    v += b0[k] + b1[k] + b2[k] + b3[k]
                v += np.float32(0.5)
                if v < np.float32(0.0):
                    v = np.float32(0.0)
                hidden2[row * 8 + j] = v
            row += 1

        # Layer 3 -> output
        for i in range(OUTPUT_SIZE):
            c0 = np.zeros(8, dtype=np.float32)
            c1 = np.zeros(8, dtype=np.float32)
            c2 = np.zeros(8, dtype=np.float32)
            c3 = np.zeros(8, dtype=np.float32)
            for c in range(0, HIDDEN_CHUNKS, 4):
                for k in range(8):
                    c0[k] += w3[(i * HIDDEN_CHUNKS + c) * 8 + k] * hidden2[c * 8 + k]
                    c1[k] += w3[(i * HIDDEN_CHUNKS + c + 1) * 8 + k] * hidden2[(c + 1) * 8 + k]
                    c2[k] += w3[(i * HIDDEN_CHUNKS + c + 2) * 8 + k] * hidden2[(c + 2) * 8 + k]
                    c3[k] += w3[(i * HIDDEN_CHUNKS + c + 3) * 8 + k] * hidden2[(c + 3) * 8 + k]
            v = np.float32(0.0)
            for k in range(8):
                v += c0[k] + c1[k] + c2[k] + c3[k]
            checksum += v + np.float32(1.0)
    
    print(f"{checksum:.6f}")

else:
    # Pure Python fallback - won't match exactly due to float64
    pass
