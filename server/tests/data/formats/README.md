These files contain the number 7 in a one-value table or dataset. The format
admission tests use them as real files, including when the server can identify
a format from its name alone.

- `one-value.h5` was written with h5py 3.14.0 using `create_dataset("value", data=[7])`.
- `one-value.parquet` was written with PyArrow 21.0.0 from `table({"value": [7]})`
  with compression disabled.
- `one-value.xls` was written with xlwt 1.3.0 with one sheet, `Measurements`,
  containing `Value` and `7` as the first two cells of column A.
