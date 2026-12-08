"""Print the median of the numbers in numbers.txt."""

from pathlib import Path


def median(values: list[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def main() -> None:
    path = Path(__file__).with_name("numbers.txt")
    values = [float(token) for token in path.read_text().split()]
    print(median(values))


if __name__ == "__main__":
    main()
