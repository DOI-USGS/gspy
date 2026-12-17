"""Finding lines and positions on the gs Dataset accessor.

line_variable, line_rows, xy, lonlat and distance_along_lines answer the
questions a map view asks of any tabular group: which column is the line,
where its rows are, and where those rows sit on Earth.
"""
import numpy as np
import pytest
import xarray as xr

import gspy  # noqa: F401 -- importing it registers the gs accessor
from gspy.gs_dataarray.Spatial_ref import Spatial_ref

MD = dict(long_name="not_defined", missing_value="not_defined")


def station_ds(x, y, line=None, line_name="line", standard_name="line",
               x_name="x", y_name="y", xy_standard_names=("projection_x_coordinate", "projection_y_coordinate"),
               units="meter", crs=None):
    """A minimal tabular dataset: index rows, optional x/y and a line column."""
    n = len(x)
    data_vars = {
        x_name: (("index",), np.asarray(x, float),
                 dict(MD, standard_name=xy_standard_names[0], units=units)),
        y_name: (("index",), np.asarray(y, float),
                 dict(MD, standard_name=xy_standard_names[1], units=units)),
    }
    if line is not None:
        data_vars[line_name] = (("index",), np.asarray(line, float), dict(MD, standard_name=standard_name))

    ds = xr.Dataset(data_vars, coords={"index": ("index", np.arange(n, dtype=np.int32))})

    if crs is not None:
        ds["spatial_ref"] = Spatial_ref.from_dict({"wkid": crs})

    return ds


class TestLineVariable:

    def test_line_is_found_by_standard_name(self):
        ds = station_ds([0, 1], [0, 1], line=[101, 102])
        assert ds.gs.line_variable == "line"

    def test_line_number_is_found_under_its_own_name(self):
        ds = station_ds([0, 1], [0, 1], line=[101, 102], line_name="line_no", standard_name="line_number")
        assert ds.gs.line_variable == "line_no"

    def test_master_line_is_not_a_line(self):
        ds = station_ds([0, 1], [0, 1], line=[101, 102], line_name="line_no", standard_name="line_number")
        ds["sline_no"] = ("index", np.array([1.0, 1.0]), dict(MD, standard_name="master_line"))
        assert ds.gs.line_variable == "line_no"

    def test_none_when_there_is_no_line_variable(self):
        assert station_ds([0, 1], [0, 1]).gs.line_variable is None


class TestLineRows:

    def test_contiguous_rows_come_back_as_slices(self):
        rows = station_ds([0, 1, 2, 3, 4], [0] * 5, line=[1, 1, 1, 2, 2]).gs.line_rows()
        assert rows == {1.0: slice(0, 3), 2.0: slice(3, 5)}

    def test_interleaved_rows_come_back_as_positions(self):
        rows = station_ds([0, 1, 2, 3, 4], [0] * 5, line=[1, 2, 1, 2, 1]).gs.line_rows()
        assert isinstance(rows[1.0], np.ndarray)
        assert np.array_equal(rows[1.0], [0, 2, 4])
        assert np.array_equal(rows[2.0], [1, 3])

    def test_a_group_with_no_line_is_one_line(self):
        assert station_ds([0, 1], [0, 1]).gs.line_rows() == {None: slice(0, 2)}

    def test_a_group_with_no_tabular_dimension_gives_nothing(self):
        assert xr.Dataset().gs.line_rows() == {}

    def test_rows_partition_every_station(self):
        rng = np.random.default_rng(42)
        line = rng.choice([101, 102, 103, 104], size=50)
        line = np.r_[[101], np.sort(line), [104]]
        rows = station_ds(np.arange(52), np.arange(52), line=line).gs.line_rows()

        counts = np.zeros(52, dtype=int)
        for positions in rows.values():
            counts[positions] += 1

        assert counts.min() == 1 and counts.max() == 1


class TestLineRuns:

    def test_runs_come_in_file_order(self):
        runs = station_ds(np.arange(6), [0] * 6, line=[1, 1, 2, 2, 1, 1]).gs.line_runs()
        assert np.array_equal(runs['value'], [1.0, 2.0, 1.0])
        assert np.array_equal(runs['start'], [0, 2, 4])
        assert np.array_equal(runs['stop'], [2, 4, 6])

    def test_a_rows_line_is_found_by_its_run(self):
        runs = station_ds(np.arange(6), [0] * 6, line=[1, 1, 2, 2, 1, 1]).gs.line_runs()
        row = 3
        assert runs['value'][np.searchsorted(runs['start'], row, side='right') - 1] == 2.0

    def test_a_group_with_no_line_is_one_run(self):
        runs = station_ds([0, 1, 2], [0, 1, 2]).gs.line_runs()
        assert list(runs['value']) == [None]
        assert list(runs['start']) == [0] and list(runs['stop']) == [3]

    def test_a_group_with_no_tabular_dimension_has_no_runs(self):
        runs = xr.Dataset().gs.line_runs()
        assert all(runs[k].size == 0 for k in ('value', 'start', 'stop'))


class TestXY:

    def test_projected_x_is_preferred_over_a_longitude_column(self):
        ds = station_ds([500000, 500010], [0, 1], crs="EPSG:32633")
        ds["lon"] = ("index", np.array([-87.0, -87.1]), dict(MD, standard_name="longitude", units="degree"))
        x, _ = ds.gs.xy()
        assert np.array_equal(x, [500000, 500010])

    def test_names_are_the_fallback(self):
        ds = station_ds([1, 2], [3, 4], xy_standard_names=("whatever_a", "whatever_b"))
        assert ds.gs.xy() == (pytest.approx([1, 2]), pytest.approx([3, 4]))

    def test_no_xy_raises(self):
        with pytest.raises(AssertionError, match="no x and y"):
            xr.Dataset().gs.xy()


class TestLonlat:

    def test_none_without_a_spatial_ref(self):
        assert station_ds([0, 1], [0, 1]).gs.lonlat() is None

    def test_a_geographic_dataset_passes_through(self):
        ds = station_ds([-87.0, -87.1], [40.0, 40.1], units="degree",
                        xy_standard_names=("longitude", "latitude"), crs="EPSG:4326")
        lon, lat = ds.gs.lonlat()
        assert np.array_equal(lon, [-87.0, -87.1]) and np.array_equal(lat, [40.0, 40.1])

    def test_a_projected_dataset_transforms(self):
        # UTM 33N's central meridian is 15 deg E, and the equator is 0 deg N.
        ds = station_ds([500000, 500000], [0, 1], crs="EPSG:32633")
        lon, lat = ds.gs.lonlat()
        assert np.allclose(lon, [15.0, 15.0], atol=1e-6)
        assert np.allclose(lat, [0.0, 0.0000090], atol=1e-5)


class TestDistanceAlongLines:

    def test_restarts_at_zero_on_each_line(self):
        ds = station_ds([0, 3, 1000, 1002], [0, 4, 4, 8], line=[1, 1, 2, 2], crs="EPSG:32633")
        assert np.allclose(ds.gs.distance_along_lines(), [0, 5, 0, np.hypot(2, 4)])

    def test_interleaved_lines_measure_along_themselves(self):
        ds = station_ds([0, 1000, 3], [0, 0, 4], line=[1, 2, 1], crs="EPSG:32633")
        assert np.allclose(ds.gs.distance_along_lines(), [0, 0, 5])

    def test_geographic_distance_is_haversine_metres(self):
        # One degree of longitude on the equator, haversine over a 6373 km sphere.
        ds = station_ds([0, 1], [0, 0], units="degree",
                        xy_standard_names=("longitude", "latitude"), crs="EPSG:4326")
        expected = 2 * np.pi * 6373000.0 / 360.0
        assert np.allclose(ds.gs.distance_along_lines(), [0, expected], rtol=1e-6)

    def test_the_property_carries_dims_and_units(self):
        ds = station_ds([0, 3], [0, 4], line=[1, 1], crs="EPSG:32633")
        out = ds.gs.distance_along_line
        assert isinstance(out, xr.DataArray)
        assert out.dims == ("index",) and out.attrs["units"] == "meter"
        assert out.attrs["standard_name"] == "Distance"
        assert np.allclose(out.values, [0, 5])

    def test_the_property_reports_metres_when_geographic(self):
        ds = station_ds([0, 1], [0, 0], units="degree",
                        xy_standard_names=("longitude", "latitude"), crs="EPSG:4326")
        assert ds.gs.distance_along_line.attrs["units"] == "m"


class TestSubset:

    def test_selecting_a_line_slices_its_rows(self):
        ds = station_ds([0, 1, 2, 3], [0] * 4, line=[1, 1, 2, 2])
        sub = ds.gs.subset("line", 2)
        assert sub.sizes["index"] == 2 and not sub["x"].isnull().any()

    def test_an_int_value_matches_float_line_keys(self):
        ds = station_ds([0, 1, 2, 3], [0] * 4, line=[1, 1, 2, 2])
        assert ds.gs.subset("line", 2).sizes["index"] == 2

    def test_other_keys_stay_a_masked_where(self):
        ds = station_ds([0, 1, 2, 3], [0] * 4, line=[1, 1, 2, 2])
        ds["quality"] = ("index", np.array([0, 1, 1, 1]), MD)
        sub = ds.gs.subset("quality", 1)
        assert sub.sizes["index"] == 4 and bool(sub["x"].isnull().any())


class TestXAxis:

    def test_x_and_y_resolve_by_standard_name(self):
        ds = station_ds([7, 8], [9, 10], x_name="easting", y_name="northing")
        assert ds.gs.x_axis("x").name == "easting"
        assert np.array_equal(ds.gs.x_axis("y").values, [9, 10])

    def test_distance_is_the_line_property(self):
        ds = station_ds([0, 3], [0, 4], line=[1, 1], crs="EPSG:32633")
        assert np.array_equal(ds.gs.x_axis("distance").values, ds.gs.distance_along_line.values)

    def test_an_unknown_axis_raises(self):
        with pytest.raises(AssertionError):
            station_ds([0], [0], crs="EPSG:32633").gs.x_axis("q")


class TestOnRealData:

    def test_skytem_groups(self, skytem_survey):
        raw = skytem_survey["data/raw_data"].ds
        proc = skytem_survey["data/processed_data"].ds

        assert raw.gs.line_variable == "line"
        assert proc.gs.line_variable == "line_no"

        for ds in (raw, proc):
            rows = ds.gs.line_rows()
            counts = np.zeros(ds.sizes["index"], dtype=int)
            for positions in rows.values():
                counts[positions] += 1
            assert counts.min() == 1

            x, y = ds.gs.xy()
            assert np.array_equal(x, ds["x"].values) and np.array_equal(y, ds["y"].values)

            lon, lat = ds.gs.lonlat()
            assert np.all(np.isfinite(lon)) and np.all(np.abs(lat) <= 90)

            d = ds.gs.distance_along_lines()
            for positions in rows.values():
                assert d[positions][0] == 0.0

    def test_plot_cross_section_rejects_an_unknown_line(self, skytem_survey):
        models = skytem_survey["models/inverted_models"].ds
        # A line missing from the dataset is an error naming it, not a KeyError deep in isel.
        with pytest.raises(AssertionError, match="not a line"):
            models.gs.plot_cross_section(999999999, "resistivity")
