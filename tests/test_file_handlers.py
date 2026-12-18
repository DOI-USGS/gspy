"""File handlers: format detection, and the contract every handler honours.

Bound to the abc contract - a handler exposes ``df``, ``metadata``, ``columns``,
``nrecords``, ``type`` and ``file_metadata`` - rather than to how any one format
parses its file.
"""
import io
import re

import numpy as np
import pandas as pd
import pytest
import xarray as xr
from gspy import Metadata, Survey
from gspy.file_handlers import (InsufficientMetadataError, aseg_gdf2_handler,
                                csv_handler, dataframe_handler, file_handler,
                                handler_for, handlers, loupe_handler, open_datafile,
                                workbench_handler, workbench_model_handler,
                                xyz_handler)
from gspy.gs_datatree.Container import Container
from gspy.gs_dataset.Tabular import Tabular

from conftest import DATA, data_row_count

RESOLVE_CSV = str(DATA / "resolve" / "data" / "Resolve.csv")
TEMPEST_DAT = str(DATA / "tempest_aseg" / "data" / "Tempest.dat")
LOUPE_DAT = str(DATA / "loupe" / "data" / "Kankakee.dat")
WORKBENCH_XYZ = str(DATA / "workbench" / "data" / "prod_726_729raw_RAW_export.xyz")
WORKBENCH_MOD = str(DATA / "workbench" / "model" / "prod_726_729_LBv2_bky_MOD_dat.xyz")
WORKBENCH_MOD_MD = str(DATA / "workbench" / "model" / "models.yml")
SKYTEM_CSV = str(DATA / "skytem_csv" / "data" / "skytem_contractor_data.csv")
SKYTEM_MD = str(DATA / "skytem_csv" / "data" / "skytem_contractor_data.yml")
# The simplest complete example: one csv, one container, no sliced systems.
MAGNETICS_CSV = str(DATA / "magnetics" / "WI_Magnetics.csv")
MAGNETICS_MD = str(DATA / "magnetics" / "WI_Magnetics_raw_data_md.yml")
MAGNETICS_SURVEY_MD = str(DATA / "magnetics" / "WI_Magnetics_survey_md.yml")

# Metadata a handler will accept but Tabular.read will not: it says nothing about
# any of the columns, which is what makes it hand back a template.
NO_VARIABLES = {"dataset_attrs": {"content": "no variables described"}}
SPATIAL_REF = {"wkid": 3071, "authority": "EPSG", "vertical_crs": "NAVD88"}

# (file, file_type, handler). The .dat cases are resolved by the sidecar next to
# the data file: a .dfn means ASEG-GDF2, a .dat.desc means Loupe.
DISPATCH = [
    (RESOLVE_CSV, None, csv_handler),
    (str(DATA / "magnetics" / "WI_Magnetics.csv"), None, csv_handler),
    (TEMPEST_DAT, None, aseg_gdf2_handler),
    (LOUPE_DAT, None, loupe_handler),
    (WORKBENCH_XYZ, None, workbench_handler),
    (WORKBENCH_MOD, None, workbench_model_handler),
    (RESOLVE_CSV, "loupe", loupe_handler),
    (RESOLVE_CSV, "aseg", aseg_gdf2_handler),
    (TEMPEST_DAT, "csv", csv_handler),
]


@pytest.fixture(scope="module")
def resolve_csv():
    """One read of Resolve.csv shared by everything that only inspects it."""
    return open_datafile(RESOLVE_CSV)


@pytest.fixture(scope="module")
def workbench_system():
    """The system a Workbench read needs, built straight from its metadata file."""
    md = Metadata.read(WORKBENCH_MOD_MD)
    system, _ = Container.Systems(nominal_system=md['nominal_system'])
    return system


class TestDispatch:

    @pytest.mark.parametrize("filename, file_type, expected",
                             DISPATCH, ids=lambda v: getattr(v, "__name__", None))
    def test_the_expected_handler_is_chosen(self, filename, file_type, expected):
        assert handler_for(filename, file_type=file_type) is expected

    def test_an_explicit_file_type_beats_the_extension(self):
        """A Loupe .dat with no .desc sidecar still needs a way in."""
        assert handler_for(RESOLVE_CSV) is csv_handler
        assert handler_for(RESOLVE_CSV, file_type="loupe") is loupe_handler

    def test_an_unknown_file_type_says_what_is_available(self):
        with pytest.raises(ValueError, match="Unknown file_type"):
            handler_for(RESOLVE_CSV, file_type="nope")

    def test_an_unknown_extension_falls_back_to_csv(self, tmp_path):
        path = tmp_path / "data.txt"
        path.write_text("a,b\n1,2\n")
        assert handler_for(str(path)) is csv_handler

    def test_a_workbench_model_beats_plain_workbench(self):
        """Both claim the file; the model handler has the higher priority."""
        assert workbench_handler.can_read(WORKBENCH_MOD)
        assert workbench_model_handler.can_read(WORKBENCH_MOD)
        assert handler_for(WORKBENCH_MOD) is workbench_model_handler

    def test_workbench_is_told_apart_from_a_workbench_model(self):
        assert xyz_handler.is_workbench(WORKBENCH_XYZ)
        assert xyz_handler.is_workbench_model(WORKBENCH_MOD)


class TestRegistry:
    """Formats register themselves, so adding one needs no edit to the dispatcher."""

    def test_every_expected_format_is_registered(self):
        assert set(handlers()) == {"csv", "aseg", "loupe", "workbench",
                                   "workbench_model", "dataframe"}

    def test_the_dataframe_handler_never_claims_a_file(self):
        """It is registered so it can be named, but detection must never land on
        it - there is no file it could read.
        """
        assert not dataframe_handler.can_read(RESOLVE_CSV)
        assert handler_for(RESOLVE_CSV) is csv_handler

    def test_registered_handlers_are_concrete_subclasses(self):
        for key, handler in handlers().items():
            assert issubclass(handler, file_handler), key
            assert handler.key == key
            assert not getattr(handler, "__abstractmethods__", None), key

    def test_an_abstract_base_is_not_dispatchable(self):
        """xyz_handler is a shared base with no read, so it must not be registered."""
        assert xyz_handler not in handlers().values()

    def test_two_handlers_cannot_claim_one_key(self):
        with pytest.raises(ValueError, match="claim the key"):
            class duplicate_handler(csv_handler, key="csv"):
                pass


class TestRead:
    """open_datafile returns an instance with the file already read."""

    @pytest.mark.parametrize("filename, expected_handler, expected_type", [
        (RESOLVE_CSV, csv_handler, "csv"),
        (TEMPEST_DAT, aseg_gdf2_handler, "aseg"),
        (LOUPE_DAT, loupe_handler, "loupe"),
    ])
    def test_read_satisfies_the_contract(self, filename, expected_handler, expected_type):
        read = open_datafile(filename, metadata={})

        assert isinstance(read, expected_handler)
        assert isinstance(read.df, pd.DataFrame)
        assert isinstance(read.metadata, dict)
        assert isinstance(read.file_metadata, dict)
        assert read.type == expected_type
        assert read.filename == filename
        assert len(read.columns) > 0
        assert read.nrecords == read.df.shape[0] > 0

    def test_csv_row_count_matches_the_file(self, resolve_csv):
        assert resolve_csv.nrecords == data_row_count(RESOLVE_CSV)

    def test_aseg_takes_its_column_names_from_the_dfn(self):
        read = open_datafile(TEMPEST_DAT, metadata={})
        assert "Line" in read.metadata, "the .dfn definitions land in metadata"
        assert read.nrecords == 2001

    def test_aseg_fixed_format_agrees_with_the_default_read(self):
        """The DFN's fortran formats describe the same columns the default
        whitespace read finds, so the two routes have to land on the same frame.
        """
        default = aseg_gdf2_handler(TEMPEST_DAT)
        default.read()
        fixed = aseg_gdf2_handler(TEMPEST_DAT)
        fixed.read(fixed_format=True)

        assert list(fixed.df.columns) == list(default.df.columns)
        assert fixed.nrecords == default.nrecords
        np.testing.assert_allclose(fixed.df.to_numpy(dtype=float),
                                   default.df.to_numpy(dtype=float))

    def test_metadata_passed_in_is_merged_with_what_the_file_knows(self):
        read = open_datafile(RESOLVE_CSV, metadata={"line": {"units": "-"}})
        assert read.metadata["line"]["units"] == "-"

    def test_a_text_column_with_a_blank_first_cell_stays_text(self, tmp_path):
        """pandas 3 marks a text column's missing value as float NaN, so the
        first row alone cannot say what type a column is: a Date column that
        opens blank was being read as mixed-type and blanked by to_numeric.
        """
        path = tmp_path / "d.csv"
        path.write_text("Line,Date\n1,\n2,2021-01-20\n3,2021-01-21\n")

        read = open_datafile(str(path), metadata={})

        assert read.df["Date"].notna().sum() == 2, "the values survived the read"
        assert str(read.df["Date"].iloc[1]) == "2021-01-20"

    def test_a_genuinely_mixed_column_is_still_coerced(self, tmp_path):
        path = tmp_path / "d.csv"
        path.write_text("id,v\n1,1\n2,\n3,2\n4,x\n")

        read = open_datafile(str(path), metadata={})
        assert read.df["v"].dtype.kind == "f"
        assert np.isnan(read.df["v"].iloc[1])

    def test_a_whitespace_delimited_file_reads_as_columns(self, tmp_path):
        path = tmp_path / "d.txt"
        path.write_text("fid line\n1 2\n3 4\n")
        assert list(open_datafile(str(path), metadata={}).df.columns) == ["fid", "line"]

    def test_a_single_column_header_with_spaces_is_not_split(self, tmp_path):
        path = tmp_path / "d.txt"
        path.write_text("some header\n1\n2\n")
        read = open_datafile(str(path), metadata={})
        assert list(read.df.columns) == ["some header"]
        assert read.df["some header"].tolist() == [1, 2]

    def test_a_comma_file_still_reads_as_comma(self, tmp_path):
        path = tmp_path / "d.csv"
        path.write_text("a,b\n1,2\n")
        assert list(open_datafile(str(path), metadata={}).df.columns) == ["a", "b"]

    def test_an_explicit_sep_wins_over_the_sniff(self, tmp_path):
        path = tmp_path / "d.txt"
        path.write_text("fid line\n1 2\n3 4\n")
        read = open_datafile(str(path), metadata={}, sep=",")
        assert len(read.df.columns) == 1

    def test_read_without_metadata_works(self):
        """No metadata is a legitimate starting point - it is how a user gets to a
        template in the first place.
        """
        assert open_datafile(RESOLVE_CSV).metadata == {}

    def test_a_handler_can_be_constructed_directly(self):
        """Dispatch is a convenience; naming a format is always allowed."""
        assert csv_handler(RESOLVE_CSV).nrecords == data_row_count(RESOLVE_CSV)


class TestInMemoryData:
    """Data can arrive already read, as a DataFrame or as a handler that has read
    its file. Both skip the disk, which is the whole point of allowing them.
    """

    def test_a_dataframe_satisfies_the_same_contract(self):
        read = open_datafile(pd.DataFrame({"line": [1, 2], "alt": [30.0, 31.0]}))

        assert isinstance(read, dataframe_handler)
        assert read.type == "dataframe"
        assert list(read.columns) == ["line", "alt"]
        assert read.nrecords == 2
        assert read.file_metadata == {}, "a frame declares nothing about itself"

    def test_the_frame_is_adopted_not_copied(self):
        df = pd.DataFrame({"line": [1, 2]})
        assert open_datafile(df).df is df

    def test_a_frame_takes_the_metadata_it_is_given(self):
        read = open_datafile(pd.DataFrame({"line": [1, 2]}),
                             metadata={"line": {"units": "-"}})
        assert read.metadata == {"line": {"units": "-"}}

    def test_wide_columns_collapse_the_same_as_they_would_in_a_file(self):
        df = pd.DataFrame({"alt": [1.0], "dbdt[0]": [1.0], "dbdt[1]": [2.0]})
        assert open_datafile(df).column_header_counts == {"alt": 1, "dbdt": 2}

    def test_a_frame_gets_a_template_like_any_other_source(self):
        df = pd.DataFrame({"line": [1, 2], "dbdt[0]": [1.0, 2.0], "dbdt[1]": [3.0, 4.0]})
        template = open_datafile(df).metadata_template()

        assert set(template["variables"]) == {"line", "dbdt"}
        assert template["variables"]["dbdt"]["dimensions"] == ["index", "??"], \
            "a wide column still asks for its second dimension"

    def test_a_frame_can_be_named_in_place_of_a_filename(self, tmp_path, monkeypatch):
        """Used wherever a filename would appear, e.g. an error message or the
        default name of a written template. chdir because that default writes to
        the working directory.
        """
        monkeypatch.chdir(tmp_path)
        handler = dataframe_handler(pd.DataFrame({"line": [1]}), name="processed_lines")

        assert handler.filename == "processed_lines"
        assert handler.write_metadata_template().name == \
               "processed_lines_metadata_template.yml"

    def test_reader_options_and_a_system_are_tolerated_and_ignored(self):
        """A call that passed pandas options or a system with a filename should
        not have to be stripped down to hand over a frame instead.
        """
        read = open_datafile(pd.DataFrame({"line": [1]}), sep=",", system={})
        assert read.nrecords == 1

    def test_something_that_is_not_a_frame_is_rejected(self):
        with pytest.raises(TypeError, match="pandas.DataFrame"):
            dataframe_handler({"line": [1, 2]})

    def test_a_handler_passes_straight_through(self):
        handler = open_datafile(RESOLVE_CSV)
        assert open_datafile(handler) is handler

    def test_metadata_is_merged_into_a_passed_handler_rather_than_replacing_it(self):
        """The reason to hand back a handler: it has already gleaned what it can
        from its own file, and the caller only overrides what it wants to.
        """
        handler = open_datafile(TEMPEST_DAT, metadata={})
        before = dict(handler.metadata["Line"])

        open_datafile(handler, metadata={"Line": {"long_name": "flight line number"}})
        after = handler.metadata["Line"]

        assert after["long_name"] == "flight line number"
        assert {k: v for k, v in after.items() if k != "long_name"} == \
               {k: v for k, v in before.items() if k != "long_name"}


def magnetics_raw_data(data):
    """The magnetics raw_data leaf, built from whatever ``data`` is.

    Goes through ``container.gs.add`` rather than ``Tabular.read`` because that is
    the path a user takes, and because Container.Data is what lifts the system
    definitions out of the metadata file before the tabular read needs them.
    """
    survey = Survey.from_dict(MAGNETICS_SURVEY_MD)
    container = survey.gs.add_container("magnetic_data", **dict(content="raw flightlines"))
    container.gs.add(key="raw_data", data=data, metadata_file=MAGNETICS_MD)

    return survey["magnetic_data/raw_data"].to_dataset()


@pytest.fixture(scope="module")
def magnetics_from_file():
    """The reference build, straight from the csv on disk."""
    return magnetics_raw_data(MAGNETICS_CSV)


class TestTabularFromMemory:
    """Ingesting the same table from a file and from memory must agree."""

    def test_a_frame_builds_the_same_dataset_as_its_file(self, magnetics_from_file):
        """The frame comes from the handler, so this pins the ingest path rather
        than how pandas happens to parse a csv.
        """
        xr.testing.assert_identical(magnetics_raw_data(open_datafile(MAGNETICS_CSV).df),
                                    magnetics_from_file)

    def test_a_handler_builds_the_same_dataset_as_its_file(self, magnetics_from_file):
        xr.testing.assert_identical(magnetics_raw_data(open_datafile(MAGNETICS_CSV)),
                                    magnetics_from_file)

    def test_a_plain_pandas_read_works_end_to_end(self):
        """The call a user would actually make, rather than one routed through gspy."""
        ds = magnetics_raw_data(pd.read_csv(MAGNETICS_CSV))
        assert ds.sizes["index"] == data_row_count(MAGNETICS_CSV)

    def test_rows_filtered_before_ingest_stay_filtered(self):
        """The reason to reach for a frame instead of a filename."""
        df = open_datafile(MAGNETICS_CSV).df
        # A line that recorded some Base_Mag. Most lines recorded none, and a
        # column of nothing but missing values cannot be ingested yet - see
        # test_a_column_a_filter_empties_completely_cannot_be_ingested.
        line = df.loc[df["Base_Mag"] != -9999.99, "Line"].iloc[0]

        ds = magnetics_raw_data(df[df["Line"] == line])

        assert 0 < ds.sizes["index"] < data_row_count(MAGNETICS_CSV)
        assert np.unique(ds["line"].values).tolist() == [line]

    @pytest.mark.xfail(strict=True, raises=ValueError,
                       reason="valid_range has no all-missing case: gspy finding")
    def test_a_column_a_filter_empties_completely_cannot_be_ingested(self):
        """Filtering rows can leave a column holding only its missing_value, and
        gspy derives valid_range by reducing over the values that are not missing.

        Pins a pre-existing defect that filtering before ingest makes easy to hit:
        the first magnetics flight line recorded no Base_Mag at all.
        """
        df = open_datafile(MAGNETICS_CSV).df

        magnetics_raw_data(df[df["Line"] == df["Line"].iloc[0]])

    def test_a_text_column_with_a_missing_first_row_ingests(self):
        """The delivered-CSV case: pandas 3 hands text columns as StringDtype and
        the first Date of a flight can be blank. Tabular must not mistake such a
        column for a numeric one and try to reduce it.
        """
        df = pd.read_csv(io.StringIO(
            "easting,northing,Date\n1.0,2.0,\n3.0,4.0,2021-01-20\n"))
        md = {"dataset_attrs": {"content": "text dates", "type": "data",
                                "structure": "tabular", "mode": "ground",
                                "method": "AEM", "instrument": "synthetic"},
              "coordinates": {"x": "easting", "y": "northing"},
              "variables": {"easting": {"standard_name": "easting", "long_name": "easting",
                                        "units": "m"},
                            "northing": {"standard_name": "northing", "long_name": "northing",
                                         "units": "m"},
                            "Date": {"standard_name": "date", "long_name": "acquisition date",
                                     "units": "-", "missing_value": -9999.99}}}

        ds = Tabular.read(df, metadata_file=md, spatial_ref=SPATIAL_REF)

        assert ds["date"].dims == ("index",)
        assert ds["date"].values[1] == "2021-01-20"
        assert "valid_range" not in ds["date"].attrs

    def test_a_frame_with_no_metadata_still_offers_a_template(self):
        """The no-metadata escape hatch has to work for in-memory data too, and it
        has no filename to name in the error.
        """
        df = pd.DataFrame({"line": [1, 2], "alt": [30.0, 31.0]})
        with pytest.raises(InsufficientMetadataError) as raised:
            Tabular.read(df, metadata_file=NO_VARIABLES, spatial_ref=SPATIAL_REF)

        assert set(raised.value.template["variables"]) == {"line", "alt"}
        assert raised.value.filename == "dataframe"


class TestFileMetadata:
    """The one slot for anything a format knows that a DataFrame cannot hold."""

    @pytest.mark.parametrize("filename", [RESOLVE_CSV, TEMPEST_DAT, LOUPE_DAT])
    def test_a_format_that_only_describes_columns_declares_nothing(self, filename):
        assert open_datafile(filename, metadata={}).file_metadata == {}

    def test_a_workbench_model_declares_its_gate_times_as_dimensions(self, workbench_system):
        read = open_datafile(WORKBENCH_MOD, metadata={}, system=workbench_system)

        dimensions = read.file_metadata["dimensions"]
        assert set(dimensions) == {"lm_gate_times", "hm_gate_times"}
        for gates in dimensions.values():
            assert len(gates["centers"]) > 0

    def test_workbench_will_not_read_without_a_system(self):
        """Its channels are named after the system's couplet labels."""
        with pytest.raises(ValueError, match="system"):
            open_datafile(WORKBENCH_XYZ, metadata={})


def workbench_model_copy(tmp_path, edit):
    """The three files of the example model, each line passed through ``edit``."""
    for kind in ("dat", "inv", "syn"):
        source = WORKBENCH_MOD.replace("_dat.xyz", f"_{kind}.xyz")
        lines = open(source).read().splitlines(keepends=True)
        (tmp_path / f"model_{kind}.xyz").write_text("".join(edit(lines)))
    return str(tmp_path / "model_dat.xyz")


def without_gate_times(lines):
    """A multi-node export: the header does not say the gate times."""
    at = next(i for i, line in enumerate(lines) if "GATE TIMES" in line)
    return lines[:at] + lines[at + 2:]


class TestWorkbench:

    def test_a_unit_in_brackets_leaves_no_trailing_underscore(self, workbench_system):
        """ALTITUDE_[m] is ALTITUDE, in meters."""
        read = open_datafile(WORKBENCH_MOD, metadata={}, system=workbench_system)

        assert "ALTITUDE_A-PRIORI_STD" in read.column_header_counts
        assert not [name for name in read.column_header_counts if name.endswith("_")]

    def test_a_yml_key_with_the_old_trailing_underscore_still_describes_its_column(self,
                                                                                  workbench_system):
        with pytest.warns(UserWarning, match="ALTITUDE_ .* ALTITUDE"):
            read = open_datafile(WORKBENCH_MOD, metadata={"ALTITUDE_": {"units": "m"}},
                                 system=workbench_system)

        assert read.metadata["ALTITUDE"]["units"] == "m"
        assert "ALTITUDE_" not in read.metadata

    def test_a_trailing_underscore_that_names_no_column_is_left_alone(self, workbench_system):
        read = open_datafile(WORKBENCH_MOD, metadata={"NOT_A_COLUMN_": {"units": "m"}},
                             system=workbench_system)

        assert "NOT_A_COLUMN_" in read.metadata

    def test_the_em_columns_are_named_after_the_couplet_labels(self, workbench_system):
        read = open_datafile(WORKBENCH_MOD, metadata={}, system=workbench_system)

        assert {"lm_z_dbdt_data", "hm_z_dbdt_datastd", "hm_z_dbdt_syn"} <= set(read.column_header_counts)

    def test_the_raw_channels_are_named_after_the_couplet_labels(self):
        md = Metadata.read(str(DATA / "workbench" / "data" / "raw_data.yml"))
        system, _ = Container.Systems(nominal_system=md["nominal_system"])

        read = open_datafile(WORKBENCH_XYZ, metadata={}, system=system)

        channels = {"LM_Z_DBDT", "LM_Z_DBDT_STD", "HM_Z_DBDT", "HM_Z_DBDT_STD"}
        assert channels == {name for name in read.column_header_counts if "Z_DBDT" in name}

    def test_rho_std1_is_the_first_rho_std(self, tmp_path, workbench_system):
        """Newer exports drop the underscore before the layer number."""
        path = workbench_model_copy(tmp_path, lambda lines: [re.sub(r"RHO_STD_(\d+)", r"RHO_STD\1", line)
                                                             for line in lines])
        read = open_datafile(path, metadata={}, system=workbench_system)

        assert read.column_header_counts["RHO_STD"] == 40

    def test_a_multi_node_export_takes_its_gate_times_from_the_system(self, tmp_path,
                                                                     workbench_system):
        read = open_datafile(workbench_model_copy(tmp_path, without_gate_times), metadata={},
                             system=workbench_system)

        assert "dimensions" not in read.file_metadata
        assert "lm_z_dbdt_data_1" in read.df.columns

    def test_a_multi_node_export_needs_the_gate_times_in_the_system(self, tmp_path):
        md = Metadata.read(WORKBENCH_MOD_MD)["nominal_system"]
        for name in ("lm_gate_times", "hm_gate_times"):
            md["dimensions"].pop(name)
        md["variables"]["couplet"].pop("gate_times")
        system, _ = Container.Systems(nominal_system=md)

        with pytest.raises(ValueError, match="system yml"):
            open_datafile(workbench_model_copy(tmp_path, without_gate_times), metadata={},
                          system=system)

    def test_x_and_y_are_read_where_utmx_and_utmy_were(self, tmp_path):
        """Newer Workbench exports call the easting and northing X and Y."""
        raw = open(WORKBENCH_XYZ).read().replace("UTMX,", "X,").replace("UTMY,", "Y,")
        path = tmp_path / "raw.xyz"
        path.write_text(raw)
        md = Metadata.read(str(DATA / "workbench" / "data" / "raw_data.yml"))
        system, _ = Container.Systems(nominal_system=md["nominal_system"])

        read = open_datafile(str(path), metadata={}, system=system)

        assert {"X", "Y"} <= set(read.df.columns)

    def test_a_yml_saying_x_and_y_reads_a_file_saying_utmx_and_utmy(self):
        md = Metadata.read(WORKBENCH_MOD_MD)
        md["coordinates"].update(x="X", y="Y")
        survey = Survey.from_dict(str(DATA / "workbench" / "survey.yml"))
        models = survey.gs.add_container("models", **dict(content="inverse models"))

        models.gs.add(key="inversion", data=WORKBENCH_MOD, metadata_file=md)

        assert survey["models/inversion"]["x"].size > 0

    def test_header_gate_times_the_system_does_not_define_are_refused(self):
        """Times measured from the waveform start, not from turn-off, say."""
        md = Metadata.read(WORKBENCH_MOD_MD)
        gates = md["nominal_system"]["dimensions"]["lm_gate_times"]
        gates["centers"] = [t + 0.0047 for t in gates["centers"]]
        survey = Survey.from_dict(str(DATA / "workbench" / "survey.yml"))
        models = survey.gs.add_container("models", **dict(content="inverse models"))

        with pytest.raises(ValueError, match="lm_gate_times"):
            models.gs.add(key="inversion", data=WORKBENCH_MOD, metadata_file=md)

    def test_a_coordinate_is_found_under_either_name(self):
        assert workbench_handler.aliases("X") == ["X", "UTMX"]
        assert workbench_handler.aliases("UTMY") == ["UTMY", "Y"]
        assert workbench_handler.aliases("ELEVATION") == ["ELEVATION"]


@pytest.fixture
def raw_system():
    md = Metadata.read(str(DATA / "workbench" / "data" / "raw_data.yml"))
    system, _ = Container.Systems(nominal_system=md["nominal_system"])
    return system


class TestWorkbenchTemplate:
    """A Workbench export says enough about itself to fill in much of its own metadata."""

    @pytest.fixture
    def model(self, workbench_system):
        return Tabular.metadata_template(WORKBENCH_MOD, system=workbench_system)

    @pytest.fixture
    def raw(self, raw_system):
        return Tabular.metadata_template(WORKBENCH_XYZ, system=raw_system)

    def test_the_gate_times_read_back_as_numbers(self, model, tmp_path):
        model.dump(str(tmp_path / "template.yml"))

        centers = Metadata.read(str(tmp_path / "template.yml"))["dimensions"]["lm_gate_times"]["centers"]

        assert len(centers) == 21
        assert all(isinstance(c, float) for c in centers)

    def test_only_the_files_own_dimensions_are_offered(self, model):
        assert set(model["dimensions"]) == {"lm_gate_times", "hm_gate_times",
                                            "layer_depth", "layers_minus_1"}

    def test_the_coordinates_are_the_files_own(self, model):
        assert model["coordinates"] == {"x": "UTMX", "y": "UTMY", "z": "ELEVATION"}

    def test_the_coordinates_are_named_as_the_file_names_them(self, tmp_path, raw_system):
        path = tmp_path / "raw.xyz"
        path.write_text(open(WORKBENCH_XYZ).read().replace("UTMX,", "X,").replace("UTMY,", "Y,"))

        template = Tabular.metadata_template(str(path), system=raw_system)

        assert template["coordinates"] == {"x": "X", "y": "Y", "z": "ELEVATION"}

    def test_the_elevation_is_up_and_asks_for_its_datum(self, model):
        assert model["variables"]["ELEVATION"]["positive"] == "up"
        assert "??" in model["variables"]["ELEVATION"]["datum"]

    def test_the_dataset_is_time_domain_em(self, model, raw):
        assert model["dataset_attrs"]["method"] == "electromagnetic, time domain"
        assert model["dataset_attrs"]["type"] == "models"
        assert raw["dataset_attrs"]["type"] == "data"

    def test_a_unit_in_brackets_is_kept(self, model):
        assert model["variables"]["ALTITUDE"]["units"] == "m"

    def test_a_layer_column_sits_on_the_layers(self, model):
        for name in ("RHO", "RHO_STD", "SIGMA", "DEP_TOP", "DEP_BOT", "THK"):
            assert model["variables"][name]["dimensions"] == ["index", "layer_depth"]
        for name in ("DEP_BOT_STD", "THK_STD"):
            assert model["variables"][name]["dimensions"] == ["index", "layers_minus_1"]

    def test_the_layers_are_bounded_by_the_depths_in_the_file(self, model):
        tops, bottoms = model["dimensions"]["layer_depth"]["bounds"]

        assert tops[:2] == pytest.approx([0.0, 0.5])
        assert bottoms[-1] == pytest.approx(450.005)
        assert len(tops) == len(bottoms) == 40

    def test_layers_whose_depths_vary_are_left_to_their_columns(self, tmp_path, workbench_system):
        def deeper_second_layer(lines):
            at = next((i for i, line in enumerate(lines) if "DEP_TOP_2 " in line), None)
            if at is None:
                return lines
            column = lines[at].removeprefix("/").split().index("DEP_TOP_2")
            values = lines[at + 1].split()
            values[column] = "0.6"
            return lines[:at + 1] + [" ".join(values) + "\n"] + lines[at + 2:]

        path = workbench_model_copy(tmp_path, deeper_second_layer)
        template = Tabular.metadata_template(path, system=workbench_system)

        assert "bounds" not in template["dimensions"]["layer_depth"]
        assert template["dimensions"]["layer_depth"]["length"] == 40

    def test_the_boundaries_between_layers_say_what_they_are_for(self, model):
        assert model["dimensions"]["layers_minus_1"]["length"] == 39
        assert model.comments[("dimensions", "layers_minus_1")]["above"]

    def test_the_em_columns_sit_on_their_couplets_gate_times(self, model):
        for kind in ("data", "datastd", "syn"):
            entry = model["variables"][f"hm_z_dbdt_{kind}"]
            assert entry["dimensions"] == ["index", "hm_gate_times"]
            assert entry["system_couplet"] == "hm_z_dbdt"

    def test_the_raw_channels_sit_on_their_couplets_gate_times(self, raw):
        for name in ("LM_Z_DBDT", "LM_Z_DBDT_STD"):
            assert raw["variables"][name]["dimensions"] == ["index", "lm_gate_times"]
            assert raw["variables"][name]["system_couplet"] == "lm_z_dbdt"

    def test_raw_gate_times_the_system_has_are_not_repeated(self, raw):
        assert "lm_gate_times" not in raw["dimensions"]

    def test_raw_gate_times_the_system_lacks_come_from_the_header(self):
        md = Metadata.read(str(DATA / "workbench" / "data" / "raw_data.yml"))["nominal_system"]
        for name in ("lm_gate_times", "hm_gate_times"):
            md["dimensions"].pop(name)
        md["variables"]["couplet"].pop("gate_times")
        system, _ = Container.Systems(nominal_system=md)

        template = Tabular.metadata_template(WORKBENCH_XYZ, system=system)

        assert len(template["dimensions"]["hm_gate_times"]["centers"]) == 37
        assert template["variables"]["HM_Z_DBDT"]["dimensions"] == ["index", "hm_gate_times"]

    @pytest.mark.parametrize("data, system", [(WORKBENCH_MOD, "workbench_system"),
                                              (WORKBENCH_XYZ, "raw_system")])
    def test_the_template_reads_back_in(self, data, system, tmp_path, request):
        system = request.getfixturevalue(system)
        Tabular.metadata_template(data, system=system).dump(str(tmp_path / "template.yml"))

        ds = Tabular.read(data, metadata_file=str(tmp_path / "template.yml"), system=system,
                          spatial_ref=SPATIAL_REF)

        assert ds["x"].size > 0

    def test_a_model_without_variables_hands_back_its_template(self):
        md = Metadata.read(WORKBENCH_MOD_MD)
        md.pop("variables")
        survey = Survey.from_dict(str(DATA / "workbench" / "survey.yml"))
        models = survey.gs.add_container("models", **dict(content="inverse models"))

        with pytest.raises(InsufficientMetadataError) as error:
            models.gs.add(key="inversion", data=WORKBENCH_MOD, metadata_file=md)

        assert error.value.template["variables"]["RHO"]["dimensions"] == ["index", "layer_depth"]


class TestColumnHeaderCounts:
    """Repeated columns are what become a second dimension on a variable."""

    @staticmethod
    def _handler_for(header, tmp_path):
        path = tmp_path / "d.csv"
        path.write_text(",".join(header) + "\n" + ",".join("1" * len(header)) + "\n")
        return open_datafile(str(path), metadata={})

    def test_bracketed_columns_collapse(self, tmp_path):
        read = self._handler_for(["alt", "dbdt[0]", "dbdt[1]", "dbdt[2]"], tmp_path)
        assert read.column_header_counts == {"alt": 1, "dbdt": 3}

    def test_trailing_integer_suffixes_collapse(self, tmp_path):
        read = self._handler_for(["alt", "gate_1", "gate_2"], tmp_path)
        assert read.column_header_counts == {"alt": 1, "gate": 2}

    def test_a_non_numeric_suffix_is_left_alone(self, tmp_path):
        """dbdt_lm_z must not collapse to dbdt_lm."""
        read = self._handler_for(["dbdt_lm_z", "dbdt_hm_z"], tmp_path)
        assert read.column_header_counts == {"dbdt_lm_z": 1, "dbdt_hm_z": 1}

    def test_trailing_float_suffixes_collapse(self, tmp_path):
        """A Tempest delivery names each gate by its time: S0X_time_1.086e-05 ..."""
        read = self._handler_for(
            ["alt", "S0X_time_1.086e-05", "S0X_time_3.256e-05", "S0X_time_5.426e-05"], tmp_path)
        assert read.column_header_counts == {"alt": 1, "S0X_time": 3}

    def test_mixed_float_forms_collapse(self, tmp_path):
        read = self._handler_for(["ch_2.5e-5", "ch_0.0001", "ch_1.0e+00"], tmp_path)
        assert read.column_header_counts == {"ch": 3}

    def test_bracketed_float_suffixes_collapse(self, tmp_path):
        read = self._handler_for(["dbdt[1.086e-05]", "dbdt[3.256e-05]"], tmp_path)
        assert read.column_header_counts == {"dbdt": 2}

    def test_a_non_finite_suffix_is_left_alone(self, tmp_path):
        """'nan'/'inf' parse as floats but no Tabular pattern could ever read them."""
        read = self._handler_for(["dbdt_nan", "dbdt_inf"], tmp_path)
        assert read.column_header_counts == {"dbdt_nan": 1, "dbdt_inf": 1}

    def test_the_real_resolve_header_finds_its_wide_columns(self, resolve_csv):
        counts = resolve_csv.column_header_counts
        assert counts["spec256_down"] == 256
        assert counts["dres_150_by5m"] == 31


class TestNumericColumnFolding:
    """Wide columns fold into one variable ordered by the number in the header,
    whether it is a gate index or a gate time."""

    GATES = [1.086e-05, 3.256e-05, 5.426e-05]

    @staticmethod
    def _metadata(dimension, variable):
        def meta(name):
            return {"standard_name": name, "long_name": name, "units": "-"}

        return {
            "dataset_attrs": {"content": "wide channels", "type": "data", "structure": "tabular",
                              "mode": "ground", "method": "AEM", "instrument": "synthetic"},
            "coordinates": {"x": "easting", "y": "northing"},
            "dimensions": {dimension: {**meta(dimension), "units": "s",
                                       "discrete": True, "centers": TestNumericColumnFolding.GATES}},
            "variables": {"easting": meta("easting"), "northing": meta("northing"),
                          variable: {**meta("em_response"), "units": "pT/s",
                                     "dimensions": ["index", dimension], "missing_value": -9999}},
        }

    def _fold(self, columns, dimension, variable):
        """columns: [(suffix, value)]; each column carries its own value so the
        folded row reads back as the columns' gate order."""
        df = pd.DataFrame({"easting": [1.0], "northing": [2.0]})
        for suffix, value in columns:
            df[f"{variable}_{suffix}"] = value

        return Tabular.read(df, metadata_file=self._metadata(dimension, variable),
                            spatial_ref=SPATIAL_REF)

    def test_float_suffixed_columns_fold_by_gate_order(self):
        ds = self._fold([("5.426e-05", 5.426e-05),
                         ("1.086e-05", 1.086e-05),
                         ("3.256e-05", 3.256e-05)], "gate_time", "S0X_time")

        assert "s0x_time" in ds
        assert ds["s0x_time"].dims == ("index", "gate_time")
        np.testing.assert_allclose(ds["gate_time"].values, self.GATES)
        np.testing.assert_allclose(ds["s0x_time"].values[0], self.GATES,
                                   err_msg="columns must fold in ascending gate-time order")

    def test_mixed_float_forms_fold_and_sort(self):
        ds = self._fold([("1.0e+00", 1.0), ("2.5e-5", 2.5e-5), ("0.0001", 1e-4)],
                        "gate_time", "ch")

        assert ds["ch"].dims == ("index", "gate_time")
        np.testing.assert_allclose(ds["ch"].values[0], [2.5e-5, 1e-4, 1.0])

    def test_integer_suffixed_columns_still_fold(self):
        """The old integer path is a subset of the numeric one."""
        df = pd.DataFrame({"easting": [1.0], "northing": [2.0],
                           "LMZ_time_0": [10.0], "LMZ_time_1": [20.0], "LMZ_time_2": [30.0]})
        md = self._metadata("gate_time", "LMZ_time")
        md["dimensions"]["gate_time"]["centers"] = [0, 1, 2]

        ds = Tabular.read(df, metadata_file=md, spatial_ref=SPATIAL_REF)

        assert ds["lmz_time"].dims == ("index", "gate_time")
        assert ds["lmz_time"].values[0].tolist() == [10.0, 20.0, 30.0]


class TestRawDataGroup:
    """A yml key names the variable; raw_data_group names the file's column group."""

    GATES = TestNumericColumnFolding.GATES

    @staticmethod
    def _md(variable, group, centers=None):
        md = TestNumericColumnFolding._metadata("gate_time", group)
        if centers is not None:
            md["dimensions"]["gate_time"]["centers"] = centers
        entry = md["variables"].pop(group)
        entry["raw_data_group"] = group
        md["variables"][variable] = entry
        return md

    @staticmethod
    def _frame(group, values_by_suffix):
        df = pd.DataFrame({"easting": [1.0], "northing": [2.0]})
        for suffix, value in values_by_suffix.items():
            df[f"{group}_{suffix}"] = value
        return df

    def test_float_suffixed_group_renames(self):
        df = self._frame("S0X_time", {"5.426e-05": 5.426e-05,
                                      "1.086e-05": 1.086e-05,
                                      "3.256e-05": 3.256e-05})

        ds = Tabular.read(df, metadata_file=self._md("S0X", "S0X_time"), spatial_ref=SPATIAL_REF)

        assert "s0x" in ds and "s0x_time" not in ds
        assert ds["s0x"].dims == ("index", "gate_time")
        np.testing.assert_allclose(ds["s0x"].values[0], self.GATES)

    def test_integer_suffixed_group_renames(self):
        df = self._frame("LMZ_time", {0: 10.0, 1: 20.0, 2: 30.0})

        ds = Tabular.read(df, metadata_file=self._md("LMZ", "LMZ_time", centers=[0, 1, 2]),
                          spatial_ref=SPATIAL_REF)

        assert ds["lmz"].values[0].tolist() == [10.0, 20.0, 30.0]

    def test_single_column_group_renames(self):
        df = self._frame("Q_time", {"1.0": 7.0})

        ds = Tabular.read(df, metadata_file=self._md("Q", "Q_time", centers=[1.0]),
                          spatial_ref=SPATIAL_REF)

        assert ds["q"].dims == ("index", "gate_time")
        assert ds["q"].values[0].tolist() == [7.0]

    def test_explicit_columns_beat_the_group_field(self):
        df = pd.DataFrame({"easting": [1.0], "northing": [2.0], "a": [5.0], "b": [6.0]})
        md = self._md("AB", "AB_time", centers=[0, 1])
        md["variables"]["AB"]["raw_data_columns"] = ["a", "b"]

        ds = Tabular.read(df, metadata_file=md, spatial_ref=SPATIAL_REF)

        assert ds["ab"].values[0].tolist() == [5.0, 6.0]

    def test_unknown_group_raises_naming_key_and_stem(self):
        df = pd.DataFrame({"easting": [1.0], "northing": [2.0]})
        md = self._md("Z", "nope")

        with pytest.raises(AssertionError, match="raw_data_group") as raised:
            Tabular.read(df, metadata_file=md, spatial_ref=SPATIAL_REF)

        assert "nope" in str(raised.value) and "Z" in str(raised.value)

    def test_a_group_claimed_twice_raises_the_second_time(self):
        df = self._frame("S0X_time", {"1.086e-05": 1.0, "3.256e-05": 2.0, "5.426e-05": 3.0})
        md = self._md("S0X", "S0X_time")
        md["variables"]["S0X2"] = dict(md["variables"]["S0X"])

        with pytest.raises(AssertionError, match="S0X_time") as raised:
            Tabular.read(df, metadata_file=md, spatial_ref=SPATIAL_REF)

        assert "S0X2" in str(raised.value)

    def test_a_key_that_is_its_own_column_wins(self):
        """A key naming a real column takes the direct path; the group field on
        it is inert, and the group needs its own entry like any other column."""
        df = self._frame("Z_time", {1: 1.0, 2: 2.0})
        df["Z"] = 9.0
        md = self._md("Z", "Z_time", centers=[1.0, 2.0])
        del md["variables"]["Z"]["dimensions"]  # direct columns are (index,) only
        md["variables"]["Z_time"] = {"standard_name": "z_time", "long_name": "z_time",
                                     "units": "-", "missing_value": -9999.0,
                                     "dimensions": ["index", "gate_time"]}

        ds = Tabular.read(df, metadata_file=md, spatial_ref=SPATIAL_REF)

        assert ds["z"].dims == ("index",)
        assert ds["z"].values.tolist() == [9.0]
        assert ds["z_time"].values[0].tolist() == [1.0, 2.0]


class TestAbcValidation:

    def test_df_must_be_a_dataframe(self, resolve_csv):
        with pytest.raises(TypeError):
            resolve_csv.df = [1, 2, 3]

    def test_metadata_must_be_a_dict(self, resolve_csv):
        with pytest.raises(TypeError):
            resolve_csv.metadata = "nope"

    def test_filename_must_be_a_string_or_path(self, resolve_csv):
        with pytest.raises(TypeError):
            resolve_csv.filename = 3


class TestMetadataTemplate:
    """The escape hatch for a user with data and no metadata."""

    def test_the_template_has_an_entry_per_collapsed_column(self, resolve_csv):
        template = resolve_csv.metadata_template()

        assert set(template["variables"]) == set(resolve_csv.column_header_counts)
        assert template["variables"]["line"] == {"standard_name": "not_defined",
                                                "long_name": "not_defined",
                                                "_FillValue": "?? or remove if not_defined",
                                                "units": "not_defined"}

    def test_a_wide_column_gets_a_dimensions_entry_to_fill_in(self, resolve_csv):
        assert resolve_csv.metadata_template()["variables"]["spec256_down"]["dimensions"] == \
               ["index", "??"]

    def test_existing_variable_metadata_wins_over_the_placeholders(self, resolve_csv):
        template = resolve_csv.metadata_template(variables={"line": {"units": "-"}})

        assert template["variables"]["line"]["units"] == "-"
        assert template["variables"]["line"]["long_name"] == "not_defined"

    def test_aseg_seeds_the_template_from_the_dfn(self):
        """The DFN already names and units every column, so a template should not
        throw that away and ask for it again.
        """
        read = open_datafile(TEMPEST_DAT, metadata={})
        entry = read.metadata_template()["variables"]["Line"]

        assert entry["standard_name"] == "line"
        assert entry["long_name"] != "not_defined"
        assert "format" not in entry, "the fortran format is ours, not the user's"

    def test_write_metadata_template_returns_the_path_it_wrote(self, resolve_csv, tmp_path):
        path = resolve_csv.write_metadata_template(tmp_path / "template.yml")

        assert path.exists()
        assert "??" in path.read_text()


class TestMissingMetadata:
    """A handler reports what a user still owes it, rather than raising."""

    def test_every_column_is_missing_when_nothing_is_described(self, resolve_csv):
        assert resolve_csv.missing_metadata({}) == \
               tuple(f"variables.{var}" for var in resolve_csv.column_header_counts)

    def test_a_described_column_drops_off_the_list(self, resolve_csv):
        described = {"standard_name": "line", "long_name": "flight line",
                     "units": "-", "missing_value": -9999}
        missing = resolve_csv.missing_metadata({"variables": {"line": described}})

        assert "variables.line" not in missing
        assert "variables.spec256_down" in missing

    def test_a_partly_described_column_reports_the_attrs_it_lacks(self, resolve_csv):
        missing = resolve_csv.missing_metadata({"variables": {"line": {"standard_name": "line"}}})

        assert {"variables.line.long_name", "variables.line.units"} <= set(missing)

    def test_placeholders_anywhere_in_the_metadata_are_reported(self, resolve_csv):
        missing = resolve_csv.missing_metadata({"dataset_attrs": {"content": "?? what ??"}})
        assert "dataset_attrs.content" in missing

    def test_a_metadata_file_that_works_leaves_nothing_missing(self):
        """The metadata behind a working example must describe every column, since
        Tabular.read needs an entry for each one.
        """
        md = Metadata.read(SKYTEM_MD)
        read = open_datafile(SKYTEM_CSV, metadata=md.get("variables", {}))

        assert read.missing_metadata(md) == ()


class TestInsufficientMetadata:
    """The template comes back attached to an exception, not as a message plus a
    file written somewhere the caller did not ask for.
    """

    @pytest.fixture
    def raised(self):
        with pytest.raises(InsufficientMetadataError) as raised:
            Tabular.read(SKYTEM_CSV, metadata_file=NO_VARIABLES, spatial_ref=SPATIAL_REF)
        return raised.value

    def test_the_error_names_the_file_it_could_not_read(self, raised):
        assert raised.filename == SKYTEM_CSV
        assert SKYTEM_CSV in str(raised)

    def test_the_error_carries_a_template_covering_every_column(self, raised):
        assert set(raised.template["variables"]) == \
               set(open_datafile(SKYTEM_CSV).column_header_counts)

    def test_the_error_lists_what_is_missing(self, raised):
        assert raised.missing
        assert all(entry.startswith("variables.") for entry in raised.missing)

    def test_the_template_can_be_written_and_read_back(self, raised, tmp_path):
        path = tmp_path / "template.yml"
        raised.template.dump(str(path))

        assert set(Metadata.read(str(path))["variables"]) == set(raised.template["variables"])

    def test_nothing_is_written_to_the_working_directory(self, tmp_path, monkeypatch):
        """Raising is the whole side effect; dumping the template is the caller's call."""
        monkeypatch.chdir(tmp_path)
        with pytest.raises(InsufficientMetadataError):
            Tabular.read(SKYTEM_CSV, metadata_file=NO_VARIABLES, spatial_ref=SPATIAL_REF)

        assert list(tmp_path.iterdir()) == []
