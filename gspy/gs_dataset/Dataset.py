import os
import json
import matplotlib.pyplot as plt

from pprint import pprint
from typing import Hashable
import numpy as np
from numpy import all, arange, asarray, diff, median, r_, zeros
from datetime import datetime
from pyproj import Transformer
from ..gs_dataarray.DataArray import DataArray
from ..gs_dataarray.Coordinate import Coordinate

from ..utilities import same_length_lists, deprecated
from ..utilities.CRS import CRS
from ..utilities.maths import haversine_distance
from ..utilities.encoding import dataset_encoding
from ..metadata.Metadata import Metadata
from ..gs_dataarray.Spatial_ref import Spatial_ref

from xarray import DataArray as xr_DataArray
from xarray import Dataset as xr_Dataset
from xarray import register_dataset_accessor

@register_dataset_accessor('gs')
class Dataset:
    """Accessor to xarray.Dataset to better handle coordinates/dimensions and variables that honour the CF convention.

    Checks necessary metadata to satisfy the CF convention, and allows use with GIS software.

    Returns
    -------
    out : xarray.Dataset

    """
    #: Attributes every GS dataset must carry. Subclasses narrow or widen this.
    required_metadata: tuple[str, ...] = ('type',
                     'structure',
                     'mode',
                     'method',
                     'instrument')

    def __init__(self, xarray_obj):
        self._obj = xarray_obj

    @property
    def attrs(self):
        return self._obj.attrs

    @attrs.setter
    def attrs(self, values:dict):
        self._obj.attrs = self._obj.attrs | values

    @property
    def is_projected(self):
        """Does the dataset have a projected spatial reference

        CF spells the geographic grid mapping latitude_longitude; anything
        else named is projected, and a dataset with no spatial_ref is not.

        Returns
        -------
        out : bool

        """
        if not 'spatial_ref' in self._obj:
            return False
        return self._obj['spatial_ref'].attrs['grid_mapping_name'] != "latitude_longitude"

    @property
    def json_metadata(self):
        return self._json_metadata

    @json_metadata.setter
    def json_metadata(self, value):
        assert isinstance(value, dict), TypeError('json_metadata must have type dict')
        self._json_metadata = value

    @property
    def spatial_ref(self):
        return self._obj['spatial_ref']

    def _variable_by_standard_name(self, names, fallback=None) -> Hashable:
        """The name of the first variable whose standard_name is in ``names``.

        The names are a preference order, so projected x wins over a lon
        column even when the dataset lists lon first. Falls back to the
        variable called ``fallback``, and to None when neither is present.

        """
        # The Variables' own attrs: indexing the Dataset would build a DataArray,
        # with its coordinates, for every name tried.
        variables = self._obj.variables
        for name in names:
            for var, variable in variables.items():
                if variable.attrs.get('standard_name') == name:
                    return var

        return fallback if fallback in self._obj else None

    @property
    def line_variable(self) -> Hashable:
        """The variable that names each row's line, or None when there is one line.

        A variable whose standard_name is 'line' or 'line_number'; a group
        with no such variable is a single line.

        """
        return self._variable_by_standard_name(('line', 'line_number'))

    def _xy_names(self) -> tuple:
        """The names of the x and y coordinates, by standard_name then by name."""
        x = self._variable_by_standard_name(('projection_x_coordinate', 'longitude'), 'x')
        y = self._variable_by_standard_name(('projection_y_coordinate', 'latitude'), 'y')
        assert x is not None and y is not None, \
            ValueError("Dataset carries no x and y coordinates, by standard_name or by the names 'x' and 'y'")

        return x, y

    def xy(self) -> tuple:
        """The station positions as (x, y) numpy arrays, in the CRS's units.

        Returns
        -------
        out : tuple of numpy.ndarray

        """
        x, y = self._xy_names()
        return self._obj[x].values, self._obj[y].values

    def lonlat(self) -> tuple:
        """The station positions as (longitude, latitude) numpy arrays, in degrees.

        x and y are transformed from the spatial_ref's CRS to EPSG:4326; a
        geographic dataset passes through. None when the dataset has no
        spatial_ref.

        Returns
        -------
        out : tuple of numpy.ndarray, or None

        """
        if 'spatial_ref' not in self._obj:
            return None

        x, y = self.xy()
        attrs = self._obj['spatial_ref'].attrs

        if attrs.get('crs_wkt') is not None:
            crs = CRS.from_wkt(str(attrs['crs_wkt']).replace("'", '"'))
        else:
            crs = CRS.from_cf(dict(attrs))

        if crs.is_geographic:
            return x, y

        return Transformer.from_crs(crs, 'EPSG:4326', always_xy=True).transform(x, y)

    def line_rows(self) -> dict:
        """The row positions of each line, along the line variable's dimension.

        Cheap enough to compute once and hold. Positions, not a mask, so a
        caller can ``isel`` a lazy file and read only a line's rows.

        Returns
        -------
        out : dict
            Line value to a slice when its rows are contiguous, else an
            array of positions. A group with no line variable is one line
            keyed None; a group with no tabular dimension gives an empty dict.

        """
        name = self.line_variable

        if name is None:
            if 'index' not in self._obj.dims:
                return {}
            return {None: slice(0, self._obj.sizes['index'])}

        values = self._obj[name].values
        unique, inverse = np.unique(values, return_inverse=True)

        # Group the rows into runs per line (stable, so file order holds within
        # a line) and note where each line's run starts and ends in that order.
        order = np.argsort(inverse, kind='stable')
        ends = np.r_[np.flatnonzero(np.diff(inverse[order])), len(values) - 1]
        starts = np.r_[0, ends[:-1] + 1]
        counts = np.bincount(inverse)

        # A run whose file rows span exactly its own count is contiguous.
        out = {}
        for k in range(len(unique)):
            key = unique[k]
            key = key.item() if isinstance(key, np.generic) else key

            first, last = order[starts[k]], order[ends[k]]
            if last - first + 1 == counts[k]:
                out[key] = slice(int(first), int(last) + 1)
            else:
                out[key] = np.flatnonzero(inverse == k)

        return out

    def line_runs(self) -> dict:
        """Each run of rows a line was flown in, in file order.

        A line flown in several pieces is several runs. As big as the runs,
        never the rows: a row's line is
        ``value[searchsorted(start, row, side='right') - 1]``.

        Returns
        -------
        out : dict
            'value' (the line of each run, None for a group with no line
            variable), 'start' and 'stop' (int64 row positions, stop
            exclusive).

        """
        pieces = []
        for value, positions in self.line_rows().items():
            if isinstance(positions, slice):
                pieces.append((value, positions.start, positions.stop))
                continue

            # Interleaved rows split where the positions stop running on by one.
            for run in np.split(positions, np.flatnonzero(np.diff(positions) != 1) + 1):
                pieces.append((value, int(run[0]), int(run[-1]) + 1))

        pieces.sort(key=lambda piece: piece[1])

        value = np.empty(len(pieces), dtype=object)
        value[:] = [piece[0] for piece in pieces]
        if all(v is not None for v in value):
            value = np.array(list(value))

        return {'value': value,
                'start': np.array([piece[1] for piece in pieces], dtype=np.int64),
                'stop': np.array([piece[2] for piece in pieces], dtype=np.int64)}

    def distance_along_lines(self) -> np.ndarray:
        """Cumulative distance travelled along each line, restarting at its first row.

        Straight-line steps in the CRS's units when projected, haversine
        metres when geographic.

        Returns
        -------
        out : numpy.ndarray

        """
        x, y = self.xy()
        out = np.zeros(x.shape[0])

        # Walk each line's own rows, so lines interleaved in the file still
        # measure along themselves rather than across their neighbours.
        for positions in self.line_rows().values():
            px, py = x[positions], y[positions]

            if self.is_projected:
                segments = np.sqrt(np.diff(px)**2 + np.diff(py)**2)
            else:
                segments = haversine_distance(px[:-1], py[:-1], px[1:], py[1:])

            out[positions] = np.r_[0.0, np.cumsum(segments)]

        return out

    def add_bounds_to_coordinate(self, name, **kwargs):
        """Adds bounds to a coordinate.

        Important
        ---------
        Make sure you call this method into a return variable

                ``ds = ds.add_coordinate_from_dict``

        Otherwise, the bounds will not be added correctly.

        Parameters
        ----------
        name : str
            Name of the variable to add bounds to.

        Returns
        -------
        Dataset
            Dataset with added bounds.

        """

        # The bounds are 2xN and need their own "nv" dimension
        self._obj = self._add_nv()

        # Now add the bound
        self._obj[name + '_bnds'] = DataArray.add_bounds_to_coordinate_dimension(self._obj[name],
                                                                               name,
                                                                               dims = (*[dim for dim in self._obj[name].dims], 'nv'),
                                                                               coords=(*[self._obj[dim] for dim in self._obj[name].dims], self._obj['nv']),
                                                                               **kwargs)
        self._obj[name].attrs['bounds'] = name + '_bnds'

        return self._obj

    def add_coordinate_from_dict(self, name, discrete=False, is_dimension=False, **kwargs):
        """Attach a coordinate/dimension to a Dataset from a dictionary.

        The DataSet is returned with the coordinate attached. Bounds are also added to the Dataset if this
        coordinate is not discrete.

        Important
        ---------
        Make sure you call this method into a return variable

                ``ds = ds.add_coordinate_from_dict``

        Otherwise, the coordinate will not be added correctly.

        Parameters
        ----------
        name : str
            Name of the coordinate
        discrete : bool, optional
            Is this coordinate discrete? by default False
        is_dimension : bool, optional
            Is this a coordinate-dimension? by default False

        Returns
        -------
        Dataset
            Dataset with added coordinate.

        See Also
        --------
        .Coordinate.Coordinate.from_dict : for pertinent Coordinate keywords and metadata

        """
        values = kwargs.pop('values', kwargs.pop('centers', None))

        if values is None:
            return self.add_coordinate_from_dict_np(name, discrete, is_dimension, values=values, **kwargs)

        if not same_length_lists(values): # Assume non 1D is list of lists.
            assert 'label' in kwargs, ValueError(f"Need label in metadata for coordinate inhomogenous sized lists {name}")
            prefix = kwargs.pop('prefix', None); prefix = "" if prefix is None else f"{prefix}_"

            for this, label in zip(values, kwargs.pop('label')):
                label = f"{prefix}{label}".lower()

                kwargs['values'] = this
                self._obj = self.add_coordinate_from_dict_np(f"{label}_{name}", discrete, is_dimension, **kwargs)
        else:
            self._obj = self.add_coordinate_from_dict_np(name, discrete, is_dimension, values=values, **kwargs)

        return self._obj


    def add_coordinate_from_dict_np(self, name, discrete=False, is_dimension=False, **kwargs):
        """Attach a coordinate/dimension to a Dataset from a dictionary.

        The DataSet is returned with the coordinate attached. Bounds are also added to the Dataset if this
        coordinate is not discrete.

        Important
        ---------
        Make sure you call this method into a return variable

                ``ds = ds.add_coordinate_from_dict``

        Otherwise, the coordinate will not be added correctly.

        Parameters
        ----------
        name : str
            Name of the coordinate
        discrete : bool, optional
            Is this coordinate discrete? by default False
        is_dimension : bool, optional
            Is this a coordinate-dimension? by default False

        Returns
        -------
        Dataset
            Dataset with added coordinate.

        See Also
        --------
        .Coordinate.Coordinate.from_dict : for pertinent Coordinate keywords and metadata

        """
        bounding_dict = dict(bounds = kwargs.get('bounds', None))
        kwargs['is_projected'] = kwargs.pop('is_projected', self.is_projected)
        name = name.lower()

        # Add the actual coordinate values
        self._obj[name] = Coordinate.from_dict(name, is_dimension=is_dimension, **kwargs)

        # Add the bounds of the coordinate
        if not discrete or bounding_dict['bounds'] is not None:
            self._obj = self.add_bounds_to_coordinate(name, **bounding_dict)

        return self._obj

    def add_coordinate_from_values(self, name, discrete=False, is_dimension=False, **kwargs):
        """Attach a coordinate/dimension to a Dataset using an array of values defining center values.

        The DataSet is returned with the coordinate attached. Bounds are also added to the Dataset if this
        coordinate is not discrete.

        Important
        ---------
        Make sure you call this method into a return variable

                ``ds = ds.add_coordinate_from_dict``

        Otherwise, the coordinate will not be added correctly.

        Parameters
        ----------
        name : str
            Name of the coordinate
        discrete : bool, optional
            Is this coordinate discrete? by default False
        is_dimension : bool, optional
            Is this a coordinate-dimension? by default False

        Returns
        -------
        Dataset
            Dataset with added coordinate.

        See Also
        --------
        .Coordinate.Coordinate.from_values : for pertinent Coordinate keywords and metadata

        """
        bounding_dict = dict(bounds = kwargs.pop('bounds', None))

        if (not is_dimension) and ('dimensions' in kwargs):
            kwargs['coords'] = kwargs.pop('coords', {key:self._obj[key] for key in kwargs['dimensions']})

        self._obj[name] = Coordinate.from_values(name, is_dimension=is_dimension, **kwargs)
        self._obj = self.assign_coords(name, name, discrete, **bounding_dict)

        return self._obj

    def add_dimensions_from_variables(self, **kwargs):
        # Create any dimensions for those referenced in the metadata dims.
        for variable in list(kwargs.keys()):
            v = kwargs[variable]
            if isinstance(v, dict):
                if 'dimensions' in v:
                    dimensions = v['dimensions']
                    if not isinstance(dimensions, list):
                        dimensions = [dimensions]

                    for dimension in dimensions:
                        if dimension not in self._obj:
                            assert dimension in kwargs, ValueError((f"dimension {dimension} specified in metadata for {variable}"
                                                                "but was not defined in either the 'dimensions' section or the 'variable' section"))
                            dim_to_add = kwargs.pop(dimension, {})
                            assert 'values' in dim_to_add, ValueError("Dimensions that are defined in the variables section must be nested with values and more metadata defined i.e. long_name, missing_value, units")
                            self._obj = self.add_coordinate_from_dict(name=dimension,
                                                                    label=kwargs.get('label', None),
                                                                    prefix=kwargs.get('prefix', None),
                                                                    is_dimension=True,
                                                                    discrete=True,
                                                                    **dim_to_add)

        return self, kwargs

    def assign_coords(self, coord, data_var, discrete=False, **kwargs):
        self._obj = self._obj.assign_coords({coord : self._obj[data_var]})
        if coord in ['x','y','z','t']:
            self._obj[coord].attrs.update({'axis':coord.upper()})
        # Add the bounds of the coordinate
        if not discrete:
            self._obj = self.add_bounds_to_coordinate(coord, **kwargs)
        return self._obj

    @deprecated
    def add_variable_from_values(self, name, **kwargs):
        return self.add_variable_from_dict(name, **kwargs)

    def add_variable_from_dict(self, name, **kwargs):
        values = kwargs.pop('values', None)
        if values is None:
            return self.add_variable_from_dict_np(name, values=values, **kwargs)

        # Catch scalars
        if not isinstance(values, list):
            return self.add_variable_from_dict_np(name, values=values, **kwargs)

        # Catch homogenous shape arrays.
        if same_length_lists(values): # Assume non 1D is list of lists.
            return self.add_variable_from_dict_np(name, values=values, **kwargs)

        # Catch non-uniform sized lists of array
        assert 'label' in kwargs, ValueError(f"Need label in metadata for coordinate inhomogenous sized lists {name}")
        dimensions = kwargs.pop('dimensions')[1]
        for this, label in zip(values, kwargs.pop('label')):
            if 'prefix' in kwargs:
                label = f"{kwargs['prefix']}_{label}".lower()

            kwargs['values'] = this
            self._obj = self.add_variable_from_dict_np(f"{label}_{name}", dimensions=f"{label}_{dimensions}", **kwargs)
        return self._obj

    def add_variable_from_dict_np(self, name, **kwargs):
        """Add a variable to the Dataset

        Automatically maintains coords on the variable given its dims.

        Important
        ---------
        Make sure you call this method into a return variable

                ``ds = ds.add_coordinate_from_dict``

        Otherwise, the variable will not be added correctly.

        Parameters
        ----------
        name : str
            Name of the variable
        values : array_like
            Values of the variable

        Returns
        -------
        Dataset
            Dataset with variable added.

        Raises
        ------
        ValueError
            If the shape of the values does not match the specified dimensions.

        """
        values = kwargs['values']

        # Add dimensions from metadata to the Dataset
        if "dimensions" in kwargs:
            if isinstance(kwargs['dimensions'], str):
                kwargs['dimensions'] = [kwargs['dimensions']]


            tmp = tuple([self._obj[vdim.lower()].size for vdim in kwargs['dimensions']])
            shp = np.shape(values)

            if len(tmp) != len(shp):
                if tmp[0] == 1:
                    shp = np.r_[1, *shp]

            shape_check = [x==y for x, y in zip(shp, tmp)]

            for i, good in enumerate(shape_check):
                dim = kwargs['dimensions'][i]
                assert good, ValueError(f"Size of data for variable {name} along dimension {dim} is {shp[i]} and does not match xarray dimension with size {tmp[i]}")

            kwargs['coords'] = {dim: self._obj.coords[dim.lower()] for dim in kwargs['dimensions']}

        if 'prefix' in kwargs:
            name = f"{kwargs.pop('prefix')}_{name}".lower()

        # drop label
        if 'label' in kwargs:
            kwargs.pop('label')

        self._obj[name] = DataArray.from_values(name, **kwargs)

        return self._obj

    def _add_nv(self):
        """Adds a required dimension to the Dataset when bounds need to be specified.

        Returns
        -------
        _type_
            _description_
        """
        if not 'nv' in self._obj:
            self._obj = self._obj.gs.add_coordinate_from_dict('nv',
                                                   values=r_[0, 1],
                                                   is_projected=False,
                                                   is_dimension=True,
                                                   discrete=True,
                                                   standard_name = 'number_of_vertices',
                                                   long_name = 'Number of vertices for bounding variables',
                                                   units = 'not_defined',
                                                   missing_value = 'not_defined')
        return self._obj


    @staticmethod
    def _system_specs(systems):
        """One set of :meth:`System.metadata_template` arguments per system asked for.

        ``systems`` is a family key, a list of them, or a mapping of the name to file
        each system under onto either its key or the arguments describing its shape.

        """
        if isinstance(systems, str):
            return [dict(key=systems)]

        if isinstance(systems, dict):
            return [dict(name=name, **(dict(key=spec) if isinstance(spec, str) else dict(spec)))
                    for name, spec in systems.items()]

        return [dict(key=key) for key in systems]

    @staticmethod
    def metadata_template(data=None, metadata_file=None, systems=None, **kwargs):
        """Metadata template for a dataset, and for the systems that recorded it.

        Parameters
        ----------
        data : str or pandas.DataFrame or gspy.file_handlers.file_handler, optional
            The data to describe, as a filename, a table already read in, or a
            handler that has already read one.
        metadata_file : str or dict, optional
            Existing metadata, whether complete or partial. Its entries win over the
            template's placeholders.
        systems : str or list or dict, optional
            Templates for the systems this dataset was recorded with. A method family
            key on its own, a list of keys, or a mapping of the name to file each
            system under onto its key or onto the arguments describing its shape::

                systems='tdem'
                systems=['tdem', 'magnetic']
                systems={'skytem_system': dict(key='tdem',
                                               transmitters=['LM', 'HM'],
                                               receivers=['z', 'x']),
                         'magnetic_system': 'magnetic'}

        Returns
        -------
        gspy.Metadata

        See Also
        --------
        gspy.gs_dataset.System.System.metadata_template : What each system looks like
        gspy.gs_dataset.System.System.templates : The families available

        """
        system = kwargs.get('system', {})
        json_md = Metadata()

        system_metadata = {}
        if metadata_file is not None:
            # assert metadata_file is not None, ValueError("metadata_file not specified")
            json_md = Metadata.read(metadata_file)

            # No systems were passed through, try to read from metadata
            if len(system) == 0:
                for key in list(json_md.keys()):
                    if "system" in key:
                        system[key] = json_md.pop(key)

                # Systems were found, create a System datatree/dataset
                from ..gs_datatree.Container import Container
                if len(system) > 0:
                    system_metadata[key] = system
                    system, _ = Container.Systems(**system)


        if systems is not None:
            from .System import System
            for spec in Dataset._system_specs(systems):
                system_metadata = Metadata.merge(system_metadata, System.metadata_template(**spec))

        # Attach apriori given system dict
        kwargs['system'] = system

        from .Tabular import Tabular
        out = Tabular.metadata_template(data,  metadata_file=json_md, **kwargs)
        out = Metadata.merge(out, system_metadata)

        return out

    def plot(self, hue, **kwargs):
        """Line profile of a variable against a horizontal coordinate

        Parameters
        ----------
        hue : str
            Variable to plot on the vertical axis

        x : str
            Horizontal coordinate, 'x' (default) or 'distance' along the line

        **kwargs :
            Passed to matplotlib.pyplot.plot

        Returns
        -------
        ax : matplotlib.Axes
            Figure handle
        splot :
            The plotted line handles

        """
        ax = kwargs.pop('ax', plt.gca())

        x = kwargs.pop('x', 'x')

        # Anything other than 'distance' is a horizontal coordinate, found by
        # standard_name when it is 'x' or 'y' and by name otherwise.
        if x == 'distance':
            x = self.distance_along_line
            xlabel = f"Distance ({x.attrs['units']})"
        else:
            x = self.x_axis(x) if x in ('x', 'y') else self._obj[x]
            xlabel = f"x\n{x.gs.label}"

        splot = plt.plot(x, self._obj[hue].values, **kwargs)

        plt.xlabel(xlabel)
        plt.ylabel(f"y\n{self._obj[hue].gs.label}")

        plt.tight_layout()

        return ax, splot

    def scatter(self, **kwargs):
        """Scatter plot of the sample positions, optionally colored by a variable

        Parameters
        ----------
        hue : str
            Variable to color the points with; without it this falls back
            to a line profile of the y coordinate

        x, y : str
            Coordinate variables for the axes (default 'x' and 'y'; the y
            coordinate never needs naming in the call)

        **kwargs :
            Passed to matplotlib.pyplot.scatter

        Returns
        -------
        ax : matplotlib.Axes
            Figure handle
        splot :
            The plotted scatter handle

        """
        ax = kwargs.pop('ax', plt.gca())

        x = kwargs.pop('x', 'x')
        y = kwargs.pop('y', 'y')

        hue = kwargs.pop('hue', None)


        if hue is None:
            return self.plot(x=x, hue=y, **kwargs)

        else:

            x = self.x_axis(x) if x in ('x', 'y') else self._obj[x]
            y = self.x_axis(y) if y in ('x', 'y') else self._obj[y]

            splot = plt.scatter(x.values, y.values, c=self._obj[hue].values, **kwargs)

            plt.xlabel(f"x\n{x.gs.label}")
            plt.ylabel(f"y\n{y.gs.label}")

            cb=plt.colorbar()
            cb.set_label(f"{hue}\n{self._obj[hue].gs.label}", rotation=-90, labelpad=30)

            plt.tight_layout()

        return ax, splot

    def set_spatial_ref(self, kwargs):
        """Set the spatial ref of the Dataset.

        Specifically adds an xarray coordinate called 'spatial_ref' which is required for GIS software and the CF convention.

        Important
        ---------
        Make sure you call this method into a return variable

                ``ds = ds.add_coordinate_from_dict``

        Otherwise, the spatial_ref will not be added correctly.

        Parameters
        ----------
        kwargs : dict, gspy.Spatial_ref, or xarray.DataArray
            * If dict: creates a Spatial_ref from a dict of metadata.
            * If an existing spatial ref, assign by reference

        Returns
        -------
        Dataset
            Dataset with spatial_ref added.

        See Also
        --------
        ...Survey.Spatial_ref : for more details of creating a Spatial_ref

        """
        if not ('spatial_ref' in self._obj):
            assert isinstance(kwargs, (dict, Spatial_ref, xr_DataArray)), TypeError("spatial_ref must have type (dict, gspy.Spatial_ref)")
            if isinstance(kwargs, dict):
                crs = Spatial_ref.from_dict(kwargs)
            else:
                crs = kwargs # This is a pre-existing Spatial_ref/DataArray

            self._obj['spatial_ref'] = crs
            self._obj = self._obj.assign_coords({'spatial_ref' : crs})

        return self._obj

    def to_netcdf(self, *args, compression=True, **kwargs):
        """Write the dataset to a netcdf file

        Every numeric variable with at least one dimension is compressed and chunked.
        Scalars and strings are left alone, since a filter buys them nothing.

        Parameters
        ----------
        args : list
            Arguments to pass to xarray.Dataset.to_netcdf
        compression : bool or dict, optional
            True for :data:`gspy.utilities.encoding.DEFAULT_COMPRESSION`, False for
            none, or a dict laid over the defaults, e.g. ``dict(complevel=9)``.
        kwargs : dict
            Keyword arguments to pass to xarray.Dataset.to_netcdf. An ``encoding``
            given for a variable wins over the defaults for that variable.

        Returns
        -------
        None

        """
        kwargs["format"] = kwargs.get("format", "NETCDF4")
        kwargs["engine"] = kwargs.get("engine", "h5netcdf")
        kwargs["encoding"] = dataset_encoding(self._obj, compression, kwargs.get("encoding"))

        self._obj.to_netcdf(*args, **kwargs)



    def write_zarr(self, filename, group, **kwargs):
        """Write to netcdf file

        Parameters
        ----------
        filename : str
            Path to the file
        group : str
            Netcdf group name to write to

        """
        mode = 'a' if os.path.isfile(filename) else 'w'
        if 'raster' in group:
            for var in self._obj.data_vars:
                if self._obj[var].attrs['missing_value'] != 'not_defined':
                    self._obj[var].attrs['_FillValue'] = self._obj[var].attrs['missing_value']
                if 'grid_mapping' in self._obj[var].attrs:
                    del self._obj[var].attrs['grid_mapping']

        self._obj.to_zarr(filename, mode=mode, group=group, **kwargs)

    def write_ncml(self, file, name, indent, no_end=False):

        st = "  "*indent

        file.write(f"{st}<group name='/{name}'>\n")
        si = "  "*(indent+1)

        if len(self._obj.dims) > 0:
            for dim in self._obj.dims:
                file.write(f"{si}<dimension name='{dim}' length='{self._obj.sizes[dim]}'/>\n")
            file.write("\n")

        if len(self._obj.attrs) > 0:
            for k, v in self._obj.attrs.items():
                if '"' in str(v):
                    v = v.replace('"',"'")
                vt = str(v).strip("\n")
                file.write(f"{si}<attribute name='{k}' value='{vt}'/>\n")
            file.write("\n")

        if len(self._obj.variables) > 0:
            for var in self._obj.variables:
                self._obj[var].gs.write_ncml(file, indent)

        if not no_end:
            file.write(f"{st}</group>\n")

    @classmethod
    def Survey(cls, **kwargs):
        """Attach an xarray.Dataset containing GS metadata or create one from a dict

        Parameters
        ----------
        kwargs : xarray.Dataset or dict
            * If xarray.Dataset checks for required metadata and spatial_ref
            * If dict, checks for required metadata and a spatial_ref definition

        See Also
        --------
        ...Survey.Spatial_ref : for more details of creating a Spatial_ref

        """
        required = ("title", "institution", "source", "history", "references")
        if isinstance(kwargs, xr_Dataset):
            assert all([x in kwargs.attrs for x in required]), ValueError(f"Dataset.attrs must contain at least {required}")
            xarray = kwargs
        else:

            assert isinstance(kwargs, dict), TypeError('metadata must have type dict')
            assert "dataset_attrs" in kwargs, ValueError("Survey metadata must contain entry 'dataset_attrs")
            assert "spatial_ref" in kwargs, ValueError("Survey metadata must contain entry 'spatial_ref")
            assert all([x in kwargs["dataset_attrs"] for x in required]), ValueError(f"dataset_attrs must contain at least {required}")

            ds = cls(xr_Dataset(attrs = {"type" : "survey"}))

            ds.attrs = kwargs["dataset_attrs"]

            for key in kwargs:
                if key not in ('spatial_ref', 'dataset_attrs', 'directory'):
                    tmpdict2 = {k: v for k, v in kwargs[key].items() if v}
                    tmpdict2 = Metadata(tmpdict2).flatten()

                    for k,v in tmpdict2.items():
                        if isinstance(v,list):

                            if isinstance(v[0],list):
                                tmpdict2[k] = str(v)
                    ds._obj[key] = xr_DataArray(attrs=tmpdict2)

            ds._obj = ds.set_spatial_ref(kwargs['spatial_ref'])

            return ds._obj

    def subset(self, key, value, **kwargs):
        """The rows where ``key`` takes ``value``.

        Selecting the line variable slices its rows out of the dataset, so a
        lazy file reads only those rows and no NaN-filled rows are kept; any
        other key falls back to a masked ``where``.

        """
        name = self.line_variable
        if name is not None and key == name:
            rows = self.line_rows()
            if value in rows:
                return self._obj.isel({self._obj[name].dims[0]: rows[value]})

        return self._obj.where(self._obj[key] == value, **kwargs)

    def interpolate(self, dx, dy, variable, **kwargs):
        from geobipy import Point

        pc3d = Point(self['x'], self['y'], None)
        pc3d.interpolate()

    def plot_cross_section(self, line_number, variable, hang_from='elevation', **kwargs):
        """Draw one line's model section, as a geobipy Model pcolor."""
        keys = [variable, 'layer_depth_bnds']

        if hang_from is not None:
            keys.append(hang_from)

        # Slice the line's rows out rather than mask them, so a lazy file
        # reads only the section being drawn.
        name = self.line_variable
        if name is None:
            subset = self._obj[keys]
        else:
            rows = self.line_rows()
            assert line_number in rows, ValueError(f"line {line_number} is not a line in this dataset")
            subset = self._obj[keys].isel({self._obj[name].dims[0]: rows[line_number]})

        from geobipy import StatArray, RectilinearMesh2D, Model

        x = subset.gs.x_axis(kwargs.pop('axis', 'x'))

        z = subset['layer_depth_bnds'].values
        z = np.hstack([z[:, 0, 0], z[-1, -1, 0]])

        if hang_from is not None:
            hanger = subset[hang_from]
            mesh = RectilinearMesh2D(x_centres = StatArray(x.values, name=x.attrs['standard_name'], units=x.attrs['units']),
                                    y_edges = StatArray(-z, name=subset['layer_depth'].attrs['standard_name'], units=subset['layer_depth'].attrs['units']),
                                    y_relative_to = StatArray(hanger.values, name=hanger.attrs['standard_name'], units=hanger.attrs['units']))
        else:
            mesh = RectilinearMesh2D(x_centres = StatArray(x.values, name=x.attrs['standard_name'], units=x.attrs['units']),
                                     y_edges = StatArray(-z, name=subset['layer_depth'].attrs['standard_name'], units=subset['layer_depth'].attrs['units']))

        v = subset[variable]
        model = Model(mesh = mesh, values=StatArray(v.values, name=v.attrs['standard_name'], units=v.attrs['units']))

        return model.pcolor(**kwargs)

    @property
    def distance_along_line(self):
        """:meth:`distance_along_lines` carried as a coordinate, in the CRS's units.

        Returns
        -------
        out : xarray.DataArray

        """
        x, _ = self._xy_names()
        x = self._obj[x]

        out = xr_DataArray(self.distance_along_lines(), dims=x.dims, coords=x.coords,
                           attrs=x.attrs | {'standard_name': 'Distance',
                                            'units': x.attrs['units'] if self.is_projected else 'm'})
        return out

    def x_axis(self, axis):
        """The horizontal axis for a profile: 'x', 'y', or 'distance' along the line."""
        if axis in ('x', 'y'):
            names = self._xy_names()
            return self._obj[names[0] if axis == 'x' else names[1]]
        elif axis == 'distance':
            return self.distance_along_line

        assert False, ValueError("axis must be in ['x', 'y', 'distance']")

    def add_timestamp(self, key='datetime', date='date', time='time', datum='1900-01-01', date_format = None):
        """Combine date and time strings into a numeric datetime
        as decimal days since datum or date-zero, add as "t" axis.

        Parameters
        ----------
        date : str
            date , if date_format is None then it can be formatted: 'YYYY-MM-DD', 'YYYY/MM/DD', 'MM-DD-YYYY', or 'MM/DD/YYYY'
        time : str
           time in format 'HH:MM:SS' or 'HH:MM:SS.sss'
        datum: str
            date and time of date-zero in format 'YYYY-MM-DD', default is '1900-01-01'
        date_format : str
            custom format for date such as 'DD/MM/YYYY'

        Returns
        -------
        self._obj
            with numeric timestamp array added to variables.
        """
        assert not key in self._obj.variables, ValueError(f"Variable {key} already exists in dataset")

        # Parse the date and time strings
        d = self._obj[date].values.astype(str)

        # Determine timestamp from dictionary formats
        if date_format == None:
            yr = "%Y?%m?%d"
            mo = "%m?%d?%Y"
            da = "%d?%m?%Y"

            dlim = '-' if '-' in d[0] else '/'
            splt = d[0].split(dlim)
            fmt = yr if len(splt[0]) == 4 else da
            # try to detect month first
            if fmt == da:
                if splt[1] > 12:
                    fmt = mo
                for i in range(len(d)):
                    if d[i].split(dlim)[1] > 12:
                        fmt = mo
                        break

            date_format = fmt.replace("?", dlim)

        t = self._obj[time].values.astype(str)
        time_format = "%H:%M:%S.%f" if '.' in t[0] else "%H:%M:%S"

        # Combine date and time and save datetime as a variable with a T coordinate
        combined_datetime = [datetime.strptime(f"{d[i]} {t[i]}", f"{date_format} {time_format}") for i in range(len(d))]

        datum_datetime = np.datetime64(datetime.strptime(datum,'%Y-%m-%d'))

        dt = (np.array(combined_datetime,dtype='datetime64[s]') - datum_datetime)/np.timedelta64(1,'D')

        varmeta = {"standard_name": key,
                   "long_name":"Time, decimal days",
                   "units":"day",
                   "missing_value":"not_defined",
                   "datum":datum}

        self = self.add_variable_from_values(key, values=dt, dimensions='index', **varmeta)

        return self._obj

    def get_all_attr(self, attr, path, **kwargs):
        for key in self._obj.data_vars:
            attrs = self._obj[key].attrs
            if attr in attrs:
                kwargs[path+f"/{key}"] = attrs.get(attr)
        return kwargs

    # System specific accessors
    @property
    def couplet_labels(self):
        if 'couplet_label' in self._obj:
            return [str(label) for label in self._obj['couplet_label'].values]

        tx = self._obj['couplet_transmitters'].values
        rx = self._obj['couplet_receivers'].values

        out = []
        for t, r in zip(tx, rx):
                out.append(f"{t}_{r}")

        return out