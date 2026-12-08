# Benchmark Fixture Implementation Plan

A simple, self-contained module with three pure-Python utility functions that serve as a fixture for benchmarking the `/implement-with-haiku` workflow.

## Implementation Plan

### Step 1: Implement slug.py

Create `scripts/bench_sample/slug.py` with a `slugify(text)` function that converts a string to a URL-friendly slug.

**Implementation details:**
- Convert input text to lowercase
- Replace spaces and common punctuation with hyphens
- Remove non-alphanumeric characters except hyphens
- Collapse consecutive hyphens into a single hyphen
- Strip leading and trailing hyphens
- Return the resulting slug string

### Step 2: Implement intervals.py

Create `scripts/bench_sample/intervals.py` with a `merge_intervals(intervals)` function that merges overlapping or adjacent intervals.

**Implementation details:**
- Accept a list of tuples: `[(start, end), ...]` where start < end
- Sort intervals by start position
- Iterate through sorted intervals and merge overlapping or adjacent ones
- Two intervals are mergeable if the second starts at or before the first ends
- Return a list of merged interval tuples in sorted order

### Step 3: Implement version.py

Create `scripts/bench_sample/version.py` with a `compare_versions(a, b)` function that compares semantic version strings.

**Implementation details:**
- Accept two version strings in semver format: "major.minor.patch" (e.g., "1.2.3")
- Parse each version into major, minor, and patch components
- Compare the components as integers, major first, then minor, then patch
- Return -1 if a < b, 0 if a == b, and 1 if a > b

### Tests (written spec-blind in Round 2)

**Step 1 test cases (slugify):**
- Input: `"Hello World"` → Output: `"hello-world"`
- Input: `"Hello, World!"` → Output: `"hello-world"`
- Input: `"  Leading and trailing  "` → Output: `"leading-and-trailing"`
- Input: `"Multiple---Hyphens"` → Output: `"multiple-hyphens"`
- Input: `"CamelCaseText"` → Output: `"camelcasetext"`

**Step 2 test cases (merge_intervals):**
- Input: `[(1, 3), (2, 6), (8, 10), (15, 18)]` → Output: `[(1, 6), (8, 10), (15, 18)]`
- Input: `[(1, 4), (4, 5)]` → Output: `[(1, 5)]`
- Input: `[(1, 2), (3, 4)]` → Output: `[(1, 2), (3, 4)]`
- Input: `[(8, 10), (1, 3), (2, 6)]` → Output: `[(1, 6), (8, 10)]` (unsorted input)
- Input: `[]` → Output: `[]`

**Step 3 test cases (compare_versions):**
- Input: `"1.2.3"`, `"1.2.3"` → Output: `0`
- Input: `"1.2.3"`, `"1.2.4"` → Output: `-1`
- Input: `"1.3.0"`, `"1.2.9"` → Output: `1`
- Input: `"2.0.0"`, `"1.9.9"` → Output: `1`
- Input: `"1.0.0"`, `"1.0.1"` → Output: `-1`
