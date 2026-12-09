# Ledger command line tool

The folder `/app/data/` holds monthly expense files in CSV form. Each file has a
header row `date,category,amount` followed by one expense per line, for example:

    date,category,amount
    2026-01-03,travel,120.50

Write an executable program `/app/ledger` with two subcommands:

- `ledger total FILE` prints the sum of the `amount` column of `FILE` with two
  decimals, followed by a newline.
- `ledger report FILE --out OUT` writes a JSON object to `OUT` that maps every
  category in `FILE` to the sum of its amounts, rounded to two decimals.

The program must work for any file in this format, not only the ones in
`/app/data/`.
