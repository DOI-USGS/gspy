from copy import deepcopy
from pprint import pprint
from numpy import arange, asarray, diff, isnan, mean, median, nanmax, nanmin, ndim, r_, std, zeros, nan, min,max
from numpy import any as npany
from numpy import dtype as npdtype
from xarray import DataArray as xr_DataArray
from xarray import DataTree as xr_DataTree
from xarray import register_dataarray_accessor
from pandas.api.types import is_string_dtype
from ..metadata.Metadata import Metadata
from ..utilities.encoding import fill_value
from pandas import Series

default_metadata = ('standard_name', 'long_name', 'missing_value', 'units')

@register_dataarray_accessor("gs")
class DataArray:
    """Accessor for xarray.DataArray.

    See Also
    --------
    DataArray.from_values : for instantiation

    """

    def __init__(self, xarray_obj):
        self._obj = xarray_obj

    @property
    def long_name(self):
        return self._obj.attrs.get('long_name', "")
    @property
    def standard_name(self):
        return self._obj.attrs.get('standard_name', "")
    @property
    def units(self):
        return self._obj.attrs.get('units', "")


    @classmethod
    def add_bounds_to_coordinate_dimension(cls, coordinate, name, bounds=None, **kwargs):
        """For an existing DataArray, compute its bounds and attach them.

        Automatically modifies any attached metadata keys.

        Parameters
        ----------
        coordinate : xarray.DataArray
            Existing DataArray inside an xarray.Dataset
        name : str
            Used purely for error messages.
        bounds : array_like, optional
            Any of the three layouts below. If absent, bounds are computed.

            * (2, size of dimension) — a row of lower edges and a row of upper edges,
              which is how the metadata files write them
            * (size of dimension + 1, ) — contiguous cell edges
            * (size of dimension, 2) — an explicit [lower, upper] pair per cell

        Returns
        -------
        xarray.DataArray

        """
        # Return if the coordinate already has bounds
        if 'bounds' in coordinate.attrs:
            return

        if bounds is None:
            bounds = zeros((coordinate.size, 2))
            center = median(diff(coordinate.values)) * 0.5
            bounds[:, 0] = coordinate.values - center
            bounds[:, 1] = coordinate.values + center
        else:
            bounds = asarray(bounds)
            centers = coordinate.values
            if bounds.shape == (centers.size+1, ):
                bounds = asarray((bounds[:-1], bounds[1:])).transpose()
            elif bounds.shape == (2, centers.size):
                # Transpose, not reshape: reshaping 2xN row-major pairs lower edges
                # with lower edges and hands cell j the bounds of cell 2j.
                bounds = bounds.T
            else:
                bounds = bounds.reshape((-1, 2))
                assert bounds.shape == (centers.size, 2), ValueError(f'bounds for coordinate {name} must have shape (2, centers)')

        attrs = coordinate.attrs.copy()
        attrs['standard_name'] = coordinate.attrs['standard_name'] + '_bounds'
        attrs['long_name'] = coordinate.attrs['long_name'] + ' cell boundaries'
        attrs['valid_range'] = cls.valid_range(bounds, name, **kwargs)

        self = xr_DataArray(bounds,
                            dims=kwargs.pop('dims', None),
                            coords=kwargs.pop('coords', None),
                            attrs=attrs)

        return self

    @staticmethod
    def check_metadata(name, **kwargs):
        """Check the metadata provided and ensure GS standard compliance, i.e. at least long_name, standard_name, and units.

        Parameters
        ----------
        name : str
            Name of the variable
        long_name : str, optional
            CF convention long name
        missing_value : int or float, optional
            Number that represents unusable data. default is 'not_defined'
        standard_name : str, optional
            CF convention standard name
        units : str, optional
            units of the coordinate

        Raises
        ------
        Exception
            If required metadata is missing.

        """
        missing = [x for x in default_metadata if x not in kwargs.keys()]
        assert len(missing) == 0, ValueError(f"Metadata for variable {name} is missing entries {missing}")

    @classmethod
    def from_values(cls, name, **kwargs):
        """Generates an xarray.DataArray using an array of values

        Wraps around the xarray.DataArray instantiator and checks for Nans and adds CF convention metadata entries like valid_range, grid_mapping.

        Parameters
        ----------
        name : str
            Name of the DataArray.
        values : array_like
            Values to assign to the DataArray.

        Other Parameters
        ----------------
        coords : dict, optional
            Dictionary of DataArrays along each dimension of this variable
        dtype : dtype, optional
            Coerce values into this dtype.
        dimensions : list of str
            names of this variables dimesions
        grid_mapping : str, optional
            Name of the grid_mapping. Default is 'spatial_ref' and refers to any attached spatial_ref class, handled by gspy
        long_name : str, optional
            CF convention long name
        missing_value : int or float, optional
            Number that represents unusable data. default is 'not_defined'
        _FillValue : int or float, optional
            Accepted as a synonym of missing_value; if both are given,
            missing_value wins
        standard_name : str, optional
            CF convention standard name
        units : str, optional
            units of the coordinate

        Returns
        -------
        xarray.DataArray

        """
        values = kwargs.pop('values')
        nd = ndim(values)

        # CF's name for the same declaration, for metadata files that state one;
        # an explicit missing_value wins, and its documented default fills the rest.
        fill = kwargs.pop('_FillValue', None)
        if kwargs.get('missing_value', 'not_defined') == 'not_defined' and fill is not None:
            kwargs['missing_value'] = fill
        kwargs.setdefault('missing_value', 'not_defined')

        if kwargs.pop('check', True):
            cls.check_metadata(name, **kwargs)
            if nd:
                assert "dimensions" in kwargs, ValueError(f"dimensions must be specified for variable {name}")

        if nd > 0:
            if not cls.is_text(values):
                kwargs['valid_range'] = cls.valid_range(values, name=name, **kwargs)

        kwargs['grid_mapping'] = kwargs.pop('grid_mapping', 'spatial_ref')

        if 'dtype' in kwargs:
            values = values.astype(kwargs['dtype'])

        # A lone number describing the whole thing stays a lone number. Wrapping it
        # only makes sense where there is a dimension of length one to lie along;
        # otherwise xarray would name the axis it invents for it, giving a 'dim_0'.
        if isinstance(values, (int, float)) and 'dimensions' in kwargs:
            values = [values]

        if "dimensions" in kwargs:
            if nd > 0:
                assert nd == len(kwargs['dimensions']), ValueError(f"Mismatching dims for {name}")

        out = xr_DataArray(values,
                name=name,
                dims=kwargs.pop('dimensions', None),
                coords=kwargs.pop('coords', None),
                attrs=kwargs)

        # On the encoding, where xarray keeps it, so it shows before the file is written.
        if out.dtype.kind in "iuf":
            out.encoding['_FillValue'] = fill_value(name, out.variable, out.dtype)
        return out

    @staticmethod
    def is_text(values):
        """Whether an array of values holds text.

        pandas 3 reads text columns as a StringDtype whose missing values are
        floats, so the first entry alone cannot tell text from numbers.
        """
        return len(values) > 0 and (isinstance(values[0], str) or is_string_dtype(values))

    @staticmethod
    def catch_nan(values, name, **kwargs):
        """Replace NaNs with the defined missing_value in the metadata.

        Parameters
        ----------
        values : array_like
            Values to check
        name : str
            Name of the variable being checked

        Other Parameters
        ----------------
        missing_value : str, optional
            Number that represents unusable data. default is 'not_defined'

        Returns
        -------
        array_like

        Raises
        ------
        If there are NaNs in the values, and no defined missing_value in the kwargs, notify the user.

        """

        if DataArray.is_text(values):
            return values

        nv = kwargs.get('missing_value', 'not_defined')

        if nv == 'not_defined':
            assert not npany(isnan(values)), ValueError((f"\nThere are NaNs or Empty values in data column {name} and no defined missing value in the json metadata file.\n"
                                                         f"Define the 'missing_value' for {name} in the json file"))
        else:
            values[isnan(values)] = nv
        return values

    @staticmethod
    def valid_range(values, name, **kwargs):
        """Generate a valid range for some values

        Parameters
        ----------
        values : array_like
            numerical array
        name : str
            name of the variable

        Other Parameters
        ----------------
        missing_value : scalar, optional
            Representation of unusable data values
        dtype : dtype, optional
            Coerce the min, max to this dtype default is values.dtype.

        Returns
        -------
        array_like
            [nanmin(values), nanmax(values)]
        """

        nv = kwargs.get('missing_value', 'not_defined')

        if isinstance(nv, str):
            values = asarray(values, dtype=kwargs.get('dtype', "float64"))
            valid_range = asarray([nanmin(values), nanmax(values)], dtype=kwargs.get('dtype', None))
        else:
            assert not isinstance(nv, str), ValueError((f"Numerical missing_value defined as a string in metadata file for variable {kwargs['standard_name']}.\n"
                                                       "Please make it a number. If this number is in scientific notation please use the following format x.xe+10 or x.xe-10."))
            tmp = values[values != nv]
            valid_range = asarray([nanmin(tmp), nanmax(tmp)], dtype=kwargs.get('dtype', None))

        return valid_range

    @property
    def label(self):
        name = self.standard_name
        if not name or name == "not_defined":
            name = self.long_name
        return f"{name} [{self.units}]"

    @staticmethod
    def metadata_template(**kwargs):
        # The template names the fill in CF form; from_values reads either key.
        # A fill is the one field a user may legitimately not have, so the
        # placeholder says so.
        template = {key: "not_defined" for key in default_metadata}
        del template['missing_value']
        template['_FillValue'] = "?? or remove if not_defined"
        return Metadata.merge(template, kwargs)

    def write_ncml(self, file, indent):
        si = "  "*(indent+1)

        dtype = str(self._obj.dtype).title()[:-2]
        obj = self._obj
        if obj.name == 'crs' or obj.dtype == 'object':
            file.write(f"{si}<variable name='{obj.name}' shape='{' '.join(obj.dims)}' type='String'>\n")
        else:
            file.write(f"{si}<variable name='{obj.name}' shape='{' '.join(obj.dims)}' type='{dtype}'>\n")

        st = "  "*(indent+2)
        for k, v in obj.attrs.items():
            if '"' in str(v):
                v = v.replace('"',"'")
            vt = str(v).strip("\n")
            file.write(f"{st}<attribute name='{k}' type='String' value='{vt}'/>\n")
        file.write(f"{si}</variable>\n\n")

    def export_dataarray(self, out_file, export_ncml=False):
        if self._obj.ndim == 0:
            print('unable to export 0D variables to csv')
            return

        if self._obj.ndim > 2:
            print('unable to export >2D variables to csv')
            return

        df = self._obj.to_pandas() #turn the variable into a dataframe
        if isinstance(self._obj, Series):
            df = df.to_frame(name = self._obj.name)

        #if this is a 2d variable, include the dimension name in the column name
        if self._obj.ndim == 2:
            df.columns = [f"{df.columns.name}_{col}" for col in df.columns]

        for c, v in self._obj.coords.items():
            if c == 'spatial_ref':
                continue
            if c == df.index.name:
                continue
            if not df.index.name in v.dims:
                continue
            if v.ndim != 1:
                print('can only include 1D coordinates. Consider exporting coordinate separately.')
                continue
            left = v.to_pandas().to_frame(name=c)
            right = df
            df = left.merge(right, on=df.index.name, how='right')
        var_out = out_file.replace('.csv', f"_{self._obj.name}.csv")
        df.to_csv(var_out)
        print('done exporting', self._obj.name)

        if export_ncml:
            ncml_file = var_out.replace('.csv', '.ncml')
            xr_DataTree(self._obj.to_dataset(), name=self._obj.name).gs.write_ncml(out_file)
            print('done exporting ncml')