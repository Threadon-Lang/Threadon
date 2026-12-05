# math

Pure-Threadon math helpers. No external libraries are needed.

```threadon
import math

def main() -> Int32
    print(math.pow_int(2, 10))        # 1024
    print(math.gcd(48, 18))           # 6
    print(math.sqrt_f(81.0))          # 9.000000
    print(math.sin_f(math.pi() / 2.0)) # 1.000000
    return 0
```

`import math`, `from math import gcd, sin_f`, or `lazyimport math` all work.

Threadon has no overloading, so integer and float variants have different names (`*_int` / `*_i64` / `*_f`).

## Constants

`pi()`, `tau()`, `half_pi()`, `quarter_pi()`, `e()`, `phi()`, `sqrt2()`, `ln2()`, `ln10()`

## Integer (Int32)

- Basics: `abs`/`iabs`, `min_int`, `max_int`, `clamp_int`, `sign`, `is_even`, `is_odd`, `mod_positive`
- Powers/number theory: `pow_int`, `factorial`, `gcd`, `lcm`, `is_coprime`, `is_prime`, `integer_sqrt`, `floor_log2`, `is_power_of_two`, `next_power_of_two`, `fib`, `is_square`, `divisor_count`
- Sums/steps: `sum_to`, `sum_squares_to`, `digit_count`, `floor_to_step`, `ceil_to_step`

## Integer (Int64)

`abs_i64`, `min_i64`, `max_i64`, `clamp_i64`, `sign_i64`

## Float64 basics

`abs_f`, `min_f`, `max_f`, `clamp_f`, `sign_f`, `copysign_f`, `square_f`, `cube_f`, `trunc_f`, `floor_f`, `ceil_f`, `round_f`, `fract_f`, `mod_f`, `wrap_f`, `avg_f`, `distance_f`, `approx_eq_f`

## Interpolation / curves

`lerp_f`, `lerp_unclamped_f`, `inverse_lerp_f`, `remap_f`, `step_f`, `smoothstep_f`, `smootherstep_f`,
`ease_in_quad_f`, `ease_out_quad_f`, `ease_in_out_quad_f`, `ease_in_cubic_f`, `ease_out_cubic_f`, `ease_in_out_cubic_f`

## Powers / roots

`sqrt_f`, `cbrt_f`, `pow_f` (integer exponent), `pow_ff` (real exponent, positive base), `hypot_f`, `hypot3_f`

## Exponential / logarithm

`exp_f`, `ln_f`, `log2_f`, `log10_f`, `log_base_f`

## Trigonometry

`sin_f`, `cos_f`, `tan_f`, `asin_f`, `acos_f`, `atan_f`, `atan2_f`,
`to_radians`/`deg_to_rad`, `to_degrees`/`rad_to_deg`,
`normalize_angle_rad`, `normalize_angle_deg`, `angle_diff_rad`, `lerp_angle_rad_f`

## Hyperbolic

`sinh_f`, `cosh_f`, `tanh_f`

## Geometry scalars

`circle_area_f`, `circle_circumference_f`, `sphere_volume_f`, `sphere_surface_f`,
`distance2_f`, `distance3_f`, `dot2_f`, `in_range_f`

Tests: `python3 -m threadon --run-tests compiler/stdlib/math/test.th`.
