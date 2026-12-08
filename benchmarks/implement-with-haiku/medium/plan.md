# Benchmark Fixture Implementation Plan (medium)

Six self-contained, pure-Python utility modules that serve as a medium-sized fixture for benchmarking the `/implement-with-haiku` workflow. Each step creates one new file under the `scripts/bench_sample/` namespace package (no `__init__.py`). The steps are independent: no step imports another, and no existing file is edited.

## Implementation Plan

### Step 1: Implement roman.py

Create `scripts/bench_sample/roman.py` with a `to_roman(n)` function that converts an integer to a Roman numeral.

**Implementation details:**
- Accept an `int` from 1 to 3999 inclusive
- Use the standard subtractive forms (IV, IX, XL, XC, CD, CM)
- Raise `ValueError` for any value outside 1 to 3999
- Return the numeral as an upper-case string

### Step 2: Implement rle.py

Create `scripts/bench_sample/rle.py` with `rle_encode(text)` and `rle_decode(pairs)` for run-length encoding.

**Implementation details:**
- `rle_encode` takes a string and returns a list of `(character, count)` tuples, one per run of identical consecutive characters, in order
- `rle_decode` takes such a list and returns the original string
- An empty string encodes to `[]`, and `[]` decodes to `""`

### Step 3: Implement luhn.py

Create `scripts/bench_sample/luhn.py` with a `luhn_valid(number)` function that checks a number string with the Luhn algorithm.

**Implementation details:**
- Remove spaces first
- Return `False` if what remains has fewer than 2 characters or contains anything other than the digits 0-9
- Starting from the rightmost digit, double every second digit; subtract 9 from any doubled value above 9
- Return `True` if the sum of all digits is divisible by 10, else `False`

### Step 4: Implement duration.py

Create `scripts/bench_sample/duration.py` with a `format_duration(seconds)` function that formats a whole number of seconds.

**Implementation details:**
- Split the value into hours, minutes and seconds; hours are not capped (no days unit)
- Join the non-zero parts as `"<h>h"`, `"<m>m"`, `"<s>s"` in that order, separated by single spaces
- Return `"0s"` for 0
- Raise `ValueError` for a negative value

### Step 5: Implement chunk.py

Create `scripts/bench_sample/chunk.py` with a `chunked(items, size)` function that splits a list into consecutive chunks.

**Implementation details:**
- Return a list of lists, each of length `size` except possibly the last, preserving order
- Return `[]` for an empty list
- Raise `ValueError` if `size` is less than 1

### Step 6: Implement caesar.py

Create `scripts/bench_sample/caesar.py` with a `caesar_shift(text, shift)` function that applies a Caesar cipher.

**Implementation details:**
- Shift each ASCII letter by `shift` positions, wrapping within the alphabet and preserving case
- `shift` may be negative or larger than 26
- Leave every other character unchanged

### Tests (written spec-blind in Round 2)

**Step 1 test cases (to_roman):**
- Input: `1` → Output: `"I"`
- Input: `4` → Output: `"IV"`
- Input: `9` → Output: `"IX"`
- Input: `58` → Output: `"LVIII"`
- Input: `1994` → Output: `"MCMXCIV"`
- Input: `3999` → Output: `"MMMCMXCIX"`
- Input: `0` → raises `ValueError`
- Input: `4000` → raises `ValueError`

**Step 2 test cases (rle_encode / rle_decode):**
- `rle_encode("aaabcc")` → `[("a", 3), ("b", 1), ("c", 2)]`
- `rle_encode("")` → `[]`
- `rle_encode("abab")` → `[("a", 1), ("b", 1), ("a", 1), ("b", 1)]`
- `rle_decode([("x", 2), ("y", 1)])` → `"xxy"`
- `rle_decode([])` → `""`
- `rle_decode(rle_encode("zzzz  q"))` → `"zzzz  q"`

**Step 3 test cases (luhn_valid):**
- Input: `"4539 3195 0343 6467"` → Output: `True`
- Input: `"8273 1232 7352 0569"` → Output: `False`
- Input: `"79927398713"` → Output: `True`
- Input: `"79927398710"` → Output: `False`
- Input: `"059"` → Output: `True`
- Input: `"0"` → Output: `False`
- Input: `"a12"` → Output: `False`

**Step 4 test cases (format_duration):**
- Input: `0` → Output: `"0s"`
- Input: `59` → Output: `"59s"`
- Input: `60` → Output: `"1m"`
- Input: `3661` → Output: `"1h 1m 1s"`
- Input: `7200` → Output: `"2h"`
- Input: `86400` → Output: `"24h"`
- Input: `-1` → raises `ValueError`

**Step 5 test cases (chunked):**
- Input: `[1, 2, 3, 4, 5]`, `2` → Output: `[[1, 2], [3, 4], [5]]`
- Input: `[]`, `3` → Output: `[]`
- Input: `[1, 2]`, `5` → Output: `[[1, 2]]`
- Input: `[1, 2, 3]`, `1` → Output: `[[1], [2], [3]]`
- Input: `[1]`, `0` → raises `ValueError`

**Step 6 test cases (caesar_shift):**
- Input: `"abc"`, `1` → Output: `"bcd"`
- Input: `"xyz"`, `3` → Output: `"abc"`
- Input: `"Hello, World!"`, `13` → Output: `"Uryyb, Jbeyq!"`
- Input: `"abc"`, `-1` → Output: `"zab"`
- Input: `"abc"`, `27` → Output: `"bcd"`
