# strings

Pure-Threadon string helpers. The language gives concatenation, indexing, slicing and comparison; this module adds the everyday helpers on top.

Strings are immutable: every function returns a new `String`. Indexes/lengths are byte offsets (same as `len` and `s[i]`).

```threadon
import strings

def main() -> Int32
    print(strings.upper("hello"))                 # HELLO
    print(strings.replace("a-b-c", "-", "_"))     # a_b_c
    print(strings.slugify("  My File Name  "))    # my-file-name
    return 0
```

## Basics

`length`, `ord`, `is_empty`, `is_blank`, `head`, `tail_char`, `tail`, `init`, `take`, `take_right`, `drop`, `drop_right`

## Case

`upper_char`, `lower_char`, `upper`, `lower`, `capitalize`, `title`, `swap_case`, `is_upper`, `is_lower`

## Trim / strip

`is_space`, `ltrim`, `rtrim`, `trim`, `strip_left_char`, `strip_right_char`, `strip_char`, `chomp`, `chomp_all`

## Search / test

`index_of`, `index_of_from`, `last_index_of`, `contains`, `contains_from`, `starts_with`, `ends_with`, `count`, `starts_with_ignore_case`, `ends_with_ignore_case`, `equals_ignore_case`, `is_digit`, `is_alpha`, `is_alnum`, `is_hex`, `is_printable_ascii`, `is_ascii_letter`, `is_ascii_digit`

## Edit / build

`replace`, `replace_first`, `replace_last`, `replace_n`, `insert_at`, `remove_at`, `reverse`, `repeat`, `pad_left`, `pad_right`, `center`, `zfill`, `surround`, `quote_double`, `quote_single`, `indent`, `unindent`

## Split / join

`split`, `join`, `chars`, `words`, `unwords`, `lines`, `unlines`

## Affixes / shape

`remove_prefix`, `remove_suffix`, `ensure_prefix`, `ensure_suffix`, `common_prefix`, `common_suffix`, `truncate`, `word_count`, `to_snake_case`, `to_kebab_case`, `slugify`

Tests: `python3 -m threadon --run-tests compiler/stdlib/strings/test.th`.
