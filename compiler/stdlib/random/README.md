# random

A deterministic pseudo-random generator in pure Threadon. It uses a 31-bit linear congruential generator:

```
state = (state * 1103515245 + 12345) mod 2**31
```

The same seed always produces the same stream. It is **not** cryptographically secure.

```threadon
import random

def main() -> Int32
    random.seed(42)
    print(random.randint(1, 6))
    print(random.rand_float())
    return 0
```

## Core

`seed(value)`, `next_int()`, `randint(lo, hi)`, `rand_float()`, `chance(percent)`

## Int32 helpers

`rand_bool()`, `one_in(n)`, `randrange(n)`, `rand_sign()`, `rand_byte()`, `dice(sides)`, `roll_sum(count, sides)`, `randint_list(count, lo, hi)`

## Float helpers

`uniform(lo, hi)`, `rand_range_float(lo, hi)`

## Choices & shuffling

`choice_int(xs)`, `shuffle_int(xs)`, `choice_str(xs)`, `shuffle_str(xs)`, `sample_int(xs, k)`, `sample_str(xs, k)`

## Strings & text

`rand_hex(n)`, `rand_alnum(n)`, `choice_char(s)`, `shuffle_string(s)`, `random_string(alphabet, n)`

The state is module-level, so all importers share one stream. Default seed is 42.

Tests: `python3 -m threadon --run-tests compiler/stdlib/random/test.th`.
