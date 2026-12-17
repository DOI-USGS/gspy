import pandas as pd
from .file_handler_abc import file_handler

class csv_handler(file_handler, key='csv'):
    """CSV handler wrapping pandas

    The catch all: anything no other format claims is read as delimited text.

    """
    #: Lower than every other format, so a more specific handler always wins.
    priority = -1

    @classmethod
    def can_read(cls, filename):
        return True

    @property
    def columns(self):
        return self.df.columns

    def metadata_template(self, **kwargs):

        out = super().metadata_template(**kwargs)
        out['variables'] = self.variable_metadata_template(**kwargs)

        return out

    @property
    def type(self):
        return 'csv'

    def read(self, metadata=None, **kwargs):
        kwargs.pop('system', None)

        # Read the csv file. Many delivered .txt and .XYZ files are whitespace-aligned
        # rather than comma-separated: sniff for that unless the caller said.
        # Header and first data row must agree on the whitespace token count, so a
        # single column with spaces in its header is not mistaken for two columns.
        if 'sep' not in kwargs and 'delim_whitespace' not in kwargs:
            with open(self.filename) as f:
                head = [line.strip() for line in f if line.strip()][:2]
            if len(head) > 1 and ',' not in head[0] \
                    and len(head[0].split()) == len(head[1].split()) > 1:
                kwargs['sep'] = r"\s+"  # pandas 3's replacement for delim_whitespace

        self.df = pd.read_csv(self.filename, na_values=['NaN'], **kwargs)

        # A text column holding both numbers and unparseable entries is what the
        # old type-disagreement check caught; taking it numerically is the fix.
        # Pure text stays put, with or without quoted numbers in it: pandas 3
        # marks its missing values as float NaN, which a first-row type test
        # reads as a second type and to_numeric would then blank the column.
        for col in self.df.columns:
            if self.df[col].dtype.kind == "O":  # text: StringDtype or object, not a number
                numeric = pd.to_numeric(self.df[col], errors="coerce")
                if 0 < numeric.notna().sum() < self.df[col].notna().sum():
                    self.df[col] = numeric

        self.metadata = {}
        self.combine_metadata(metadata)

    @classmethod
    def to_file(cls, tabular, filename):
        """Write a gspy Tabular out as a csv.

        A classmethod because writing needs no file to have been read.

        """
        tmpdf = tabular._obj.xr_to_dataframe()
        tmpdf.to_csv(filename, index=None)
