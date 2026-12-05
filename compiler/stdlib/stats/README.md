# stats

Descriptive statistics for `List[Int32]` and `List[Float64]`, built on the `lists` and `math` modules. All functions are pure Threadon.

```threadon
import stats

def main() -> Int32
    xs: List[Int32] = [2, 4, 4, 4, 5, 5, 7, 9]
    print(stats.mean_int(xs))        # 5.0
    print(stats.stddev_int(xs))      # 2.0
    print(stats.corr_int(xs, xs))    # 1.0
    return 0
```

## Int32

- **Central tendency**: `sum_int`, `mean_int`, `median_int`, `mode_int`
- **Spread**: `min_int`, `max_int`, `range_int`, `variance_int`, `stddev_int`, `sample_variance_int`, `sample_stddev_int`, `sum_sq_int`
- **Shape**: `skewness_int`, `kurtosis_int`
- **Quantiles**: `quantile_int`, `percentile_int`, `iqr_int`, `mad_int`
- **Association**: `cov_int`, `corr_int`
- **Other means**: `geometric_mean_int`, `harmonic_mean_int`
- **Standardization**: `zscore_int`

## Float64

- **Central tendency**: `sum_float`, `mean_float`, `median_float`, `mode_float`
- **Spread**: `min_float`, `max_float`, `range_float`, `variance_float`, `stddev_float`, `sample_variance_float`, `sample_stddev_float`, `sum_sq_float`
- **Shape**: `skewness_float`, `kurtosis_float`
- **Quantiles**: `quantile_float`, `percentile_float`, `iqr_float`, `mad_float`
- **Association**: `cov_float`, `corr_float`
- **Other means**: `geometric_mean_float`, `harmonic_mean_float`
- **Standardization**: `zscore_float`

Variance is **population** (divide by N). Use `sample_variance_*` for N-1 denominator. Empty lists produce 0 or 0.0.

Tests: `python3 -m threadon --run-tests compiler/stdlib/stats/test.th`.
