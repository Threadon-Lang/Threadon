# lists

Pure-Threadon helpers for `List[Int32]` and `List[String]`. Threadon has no overloading, so names are suffixed (`*_int`, `*_str`).

Lists are passed by value, so functions return a new list/value and do not mutate the caller's list.

```threadon
import lists

def main() -> Int32
    xs: List[Int32] = [5, 1, 4, 1]
    ys: List[Int32] = lists.sort_int(xs)
    print(lists.join_int(ys, ","))   # 1,1,4,5
    print(lists.sum_int(ys))         # 11
    return 0
```

## Int32 lists

- Build/copy: `range_list`, `range_from_to`, `range_step`, `fill_int`, `copy_int`, `append_int`, `prepend_int`, `extend_int`
- Basics: `is_empty_int`, `first_int`, `last_int`, `sum_int`, `product_int`, `average_int`, `min_int`, `max_int`, `min_index_int`, `max_index_int`
- Search: `contains_int`, `index_int`, `count_int`, `equals_int`, `starts_with_int`, `ends_with_int`
- Slice/edit: `slice_int`, `take_int`, `drop_int`, `take_right_int`, `drop_right_int`, `set_at_int`, `insert_at_int`, `remove_at_int`, `remove_value_int`, `swap_int`, `reverse_int`, `rotate_int`
- Map/filter: `map_add_int`, `map_mul_int`, `map_abs_int`, `map_clamp_int`, `filter_positive_int`, `filter_even_int`, `filter_odd_int`
- Checks/math: `count_positive_int`, `count_negative_int`, `sum_abs_int`, `any_positive_int`, `all_nonzero_int`, `all_positive_int`, `dot_int`
- Order: `sort_int`, `sort_desc_int`, `unique_int`, `join_int`

## String lists

`is_empty_str`, `first_str`, `last_str`, `append_str`, `extend_str`, `copy_str`, `contains_str`, `index_str`, `count_str`, `equals_str`, `slice_str`, `take_str`, `drop_str`, `remove_at_str`, `set_at_str`, `reverse_str`, `sort_str`, `sort_desc_str`, `unique_str`, `join_str`

Tests: `python3 -m threadon --run-tests compiler/stdlib/lists/test.th`.
