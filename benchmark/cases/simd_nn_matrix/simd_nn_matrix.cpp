// SIMD Neural Network Benchmark - C++ reference (scalar)
// Matches the Threadon SIMDMatrix version algorithm (64 -> 64 -> 64 -> 16).

#include <cstdio>
#include <vector>

int main() {
    constexpr int INPUT_SIZE = 64;
    constexpr int HIDDEN_SIZE = 64;
    constexpr int OUTPUT_SIZE = 16;
    constexpr int CHUNKS = INPUT_SIZE / 8;
    constexpr int HIDDEN_CHUNKS = HIDDEN_SIZE / 8;

    // Weights laid out as flat arrays: [row][chunk][lane]
    std::vector<float> w1(HIDDEN_SIZE * CHUNKS * 8, 0.5f);
    std::vector<float> w2(HIDDEN_SIZE * HIDDEN_CHUNKS * 8, 0.5f);
    std::vector<float> w3(OUTPUT_SIZE * HIDDEN_CHUNKS * 8, 0.5f);

    // Input activation
    std::vector<float> x0(CHUNKS * 8, 1.0f);

    float checksum = 0.0f;

    for (int iter = 0; iter < 500; ++iter) {
        // Layer 1 -> hidden1
        std::vector<float> hidden1(HIDDEN_CHUNKS * 8, 0.0f);
        int row = 0;
        for (int i = 0; i < HIDDEN_SIZE; i += 8) {
            for (int j = 0; j < 8; ++j) {
                float acc[8] = {0};
                for (int c = 0; c < CHUNKS; c += 4) {
                    for (int k = 0; k < 8; ++k) {
                        acc[k] += w1[((i + j) * CHUNKS + c) * 8 + k] * x0[c * 8 + k];
                        acc[k] += w1[((i + j) * CHUNKS + c + 1) * 8 + k] * x0[(c + 1) * 8 + k];
                        acc[k] += w1[((i + j) * CHUNKS + c + 2) * 8 + k] * x0[(c + 2) * 8 + k];
                        acc[k] += w1[((i + j) * CHUNKS + c + 3) * 8 + k] * x0[(c + 3) * 8 + k];
                    }
                }
                float v = 0.0f;
                for (int k = 0; k < 8; ++k) v += acc[k];
                v += 0.25f;
                if (v < 0.0f) v = 0.0f;
                hidden1[row * 8 + j] = v;
            }
            row++;
        }

        // Layer 2 -> hidden2
        std::vector<float> hidden2(HIDDEN_CHUNKS * 8, 0.0f);
        row = 0;
        for (int i = 0; i < HIDDEN_SIZE; i += 8) {
            for (int j = 0; j < 8; ++j) {
                float acc[8] = {0};
                for (int c = 0; c < HIDDEN_CHUNKS; c += 4) {
                    for (int k = 0; k < 8; ++k) {
                        acc[k] += w2[((i + j) * HIDDEN_CHUNKS + c) * 8 + k] * hidden1[c * 8 + k];
                        acc[k] += w2[((i + j) * HIDDEN_CHUNKS + c + 1) * 8 + k] * hidden1[(c + 1) * 8 + k];
                        acc[k] += w2[((i + j) * HIDDEN_CHUNKS + c + 2) * 8 + k] * hidden1[(c + 2) * 8 + k];
                        acc[k] += w2[((i + j) * HIDDEN_CHUNKS + c + 3) * 8 + k] * hidden1[(c + 3) * 8 + k];
                    }
                }
                float v = 0.0f;
                for (int k = 0; k < 8; ++k) v += acc[k];
                v += 0.5f;
                if (v < 0.0f) v = 0.0f;
                hidden2[row * 8 + j] = v;
            }
            row++;
        }

        // Layer 3 -> output
        for (int i = 0; i < OUTPUT_SIZE; ++i) {
            float acc[8] = {0};
            for (int c = 0; c < HIDDEN_CHUNKS; c += 4) {
                for (int k = 0; k < 8; ++k) {
                    acc[k] += w3[(i * HIDDEN_CHUNKS + c) * 8 + k] * hidden2[c * 8 + k];
                    acc[k] += w3[(i * HIDDEN_CHUNKS + c + 1) * 8 + k] * hidden2[(c + 1) * 8 + k];
                    acc[k] += w3[(i * HIDDEN_CHUNKS + c + 2) * 8 + k] * hidden2[(c + 2) * 8 + k];
                    acc[k] += w3[(i * HIDDEN_CHUNKS + c + 3) * 8 + k] * hidden2[(c + 3) * 8 + k];
                }
            }
            float v = 0.0f;
            for (int k = 0; k < 8; ++k) v += acc[k];
            checksum += v + 1.0f;
        }
    }

    printf("%.6f\n", checksum);
    return 0;
}
