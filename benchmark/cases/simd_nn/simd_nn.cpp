// SIMD Neural Network Benchmark - C++ reference
//
// A dense 256 -> 256 -> 256 -> 64 feed-forward network, matching the Threadon
// implementation.  This is deliberately a straightforward scalar
// std::vector<float> implementation so the benchmark measures the language
// runtime rather than hand-written intrinsics.
#include <cstdio>
#include <vector>

int main() {
    const int N = 256, H = 256, O = 64, iters = 500;
    std::vector<float> w1(H * N, 0.5f), w2(H * H, 0.5f), w3(O * H, 0.5f);
    std::vector<float> x(N, 1.0f), h1(H), h2(H), out(O);
    float checksum = 0.0f;
    for (int it = 0; it < iters; ++it) {
        for (int i = 0; i < H; ++i) {
            float s = 0.0f;
            for (int k = 0; k < N; ++k) s += w1[i * N + k] * x[k];
            s += 0.25f;
            h1[i] = s < 0.0f ? 0.0f : s;
        }
        for (int i = 0; i < H; ++i) {
            float s = 0.0f;
            for (int k = 0; k < H; ++k) s += w2[i * H + k] * h1[k];
            s += 0.5f;
            h2[i] = s < 0.0f ? 0.0f : s;
        }
        for (int i = 0; i < O; ++i) {
            float s = 0.0f;
            for (int k = 0; k < H; ++k) s += w3[i * H + k] * h2[k];
            out[i] = s + 1.0f;
            checksum += out[i];
        }
    }
    std::printf("%f\n", checksum);
    return 0;
}
