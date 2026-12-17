"""quick_convert: splitting headers into numbered groups, and giving each group a dimension."""
import numpy as np
import pytest

import gspy
from gspy.convert import _assign_dimensions, _numbered_groups

FREQ = {"frequency": {"centers": [380, 1776, 3345, 8171, 41020, 129550], "units": "Hz"},
        "channel": {"centers": ["in-phase", "quadrature"], "units": "not_defined"}}

GATES3 = {"gate_times": {"centers": [1.0855e-05, 3.2555e-05, 5.4255e-05], "units": "s"}}


def _group(stem, values):
    return {stem: [(f"{stem}_{v}", float(v)) for v in values]}


class TestNumberedGroups:

    def test_groups_split_at_the_trailing_number(self):
        groups, singles = _numbered_groups(["fid", "mag", "on[0]", "on[1]",
                                            "S0X_time_1.086e-05", "S0X_time_3.256e-05"])

        assert sorted(groups) == ["S0X_time", "on"]
        assert [v for _, v in groups["on"]] == [0.0, 1.0]
        assert [v for _, v in groups["S0X_time"]] == [1.086e-05, 3.256e-05]
        assert singles == {"fid": 1, "mag": 1}

    def test_a_lone_numbered_column_is_not_a_group(self):
        groups, singles = _numbered_groups(["LMZ_time_0"])
        assert groups == {}
        assert singles == {"LMZ_time_0": 1}


class TestAssignDimensions:

    def test_values_match_a_dimension_exactly(self):
        groups = _group("I", [380, 1776, 3345, 8171, 41020, 129550])
        assigned, created = _assign_dimensions(groups, FREQ)
        assert assigned == {"I": "frequency"}
        assert created == {}

    def test_rounded_header_values_still_match(self):
        groups = _group("S0X_time", [1.086e-05, 3.256e-05, 5.426e-05])
        assigned, created = _assign_dimensions(groups, GATES3)
        assert assigned == {"S0X_time": "gate_times"}
        assert created == {}

    def test_consecutive_indices_match_a_unique_dimension_length(self):
        dims = {"gate_times": {"centers": [float(i) for i in range(34)]}}
        assigned, created = _assign_dimensions(_group("off", range(34)), dims)
        assert assigned == {"off": "gate_times"}

    def test_an_ambiguous_length_raises_naming_candidates(self):
        dims = {"a_times": {"centers": list(range(34))}, "b_times": {"centers": list(range(34))}}
        with pytest.raises(ValueError, match="off") as raised:
            _assign_dimensions(_group("off", range(34)), dims)
        assert "a_times" in str(raised.value) and "b_times" in str(raised.value)

    def test_unmatched_group_gets_a_placeholder(self):
        groups = _group("on", range(32))
        dims = {"gate_times": {"centers": [float(i) for i in range(34)]}}

        assigned, created = _assign_dimensions(groups, dims)

        assert assigned == {"on": "on_channels"}
        assert created["on_channels"]["centers"] == list(range(32))
        assert created["on_channels"]["units"] == "not_defined"
        assert created["on_channels"]["discrete"] is True

    def test_a_partial_value_match_is_not_a_match(self):
        """Half a system's gates is a different file than all of them; attaching
        the full coordinate would misshape the variable, so the group gets a
        placeholder dimension instead."""
        groups = _group("I", [380, 1776])
        assigned, created = _assign_dimensions(groups, FREQ)
        assert assigned == {"I": "i_channels"}
        assert len(created["i_channels"]["centers"]) == 2

    def test_override_with_an_existing_dim(self):
        groups = _group("on", range(32))
        dims = {"gate_times": {"centers": [float(i) for i in range(34)]}}
        assigned, created = _assign_dimensions(groups, dims, overrides={"on": "gate_times"})
        assert assigned == {"on": "gate_times"}
        assert created == {}

    def test_override_with_a_new_dim_uses_the_suffix_values(self):
        groups = _group("S0X_time", [1.086e-05, 3.256e-05, 5.426e-05])
        assigned, created = _assign_dimensions(groups, GATES3, overrides={"S0X_time": "hm_times"})
        assert assigned == {"S0X_time": "hm_times"}
        assert created["hm_times"]["centers"] == [1.086e-05, 3.256e-05, 5.426e-05]

    def test_a_placeholder_from_a_mixed_case_stem_is_lowercase(self):
        """Tabular lowercases dimension names, so a created name must already be
        lowercase or the variable's dims and its coordinate part company."""
        groups = _group("I", [381, 1829, 3385, 8261, 40430, 133400])
        dims = {"frequency": {"centers": [381, 1829, 3385, 8261, 30430, 133400]}}

        assigned, created = _assign_dimensions(groups, dims)

        assert assigned == {"I": "i_channels"}
        assert "i_channels" in created and created["i_channels"]["long_name"] == "I channels"

    def test_complete_value_match_on_two_dims_raises(self):
        dims = {"frequency": {"centers": [1, 2, 3]}, "codes": {"centers": [1, 2, 3]}}
        with pytest.raises(ValueError, match="frequency") as raised:
            _assign_dimensions(_group("c", [1, 2, 3]), dims)
        assert "codes" in str(raised.value)


AERO_WINDOWS = [
    (4.4218e-05, 7.1996e-05), (7.1995e-05, 9.9773e-05), (9.9773e-05, 1.2755e-04),
    (1.2755e-04, 1.5533e-04), (1.5533e-04, 1.8311e-04), (1.8311e-04, 2.1088e-04),
    (2.1088e-04, 2.3866e-04), (2.3866e-04, 2.6644e-04), (2.6644e-04, 2.9422e-04),
    (2.9422e-04, 3.2200e-04), (3.2200e-04, 3.4977e-04), (3.4977e-04, 3.7755e-04),
    (3.7755e-04, 4.0533e-04), (4.0533e-04, 4.3311e-04), (4.3311e-04, 4.6088e-04),
    (4.6088e-04, 4.8866e-04), (4.8866e-04, 5.1644e-04), (5.1644e-04, 5.7200e-04),
    (5.7200e-04, 6.2755e-04), (6.2755e-04, 7.1088e-04), (7.1088e-04, 7.9422e-04),
    (7.9422e-04, 8.7755e-04), (8.7755e-04, 9.8866e-04), (9.8866e-04, 1.0998e-03),
    (1.0998e-03, 1.2387e-03), (1.2387e-03, 1.3776e-03), (1.3776e-03, 1.5442e-03),
    (1.5442e-03, 1.7109e-03), (1.7109e-03, 1.9331e-03), (1.9331e-03, 2.1553e-03),
    (2.1553e-03, 2.4053e-03), (2.4053e-03, 2.6831e-03), (2.6831e-03, 3.0164e-03),
    (2.9970e-03, 3.3970e-03),
]

RESOLVE_TABLE = ("freq   tor    tmom      tx      ty      tzoff  ror     rmom       rx    ry      rzoff\n"
                 "380\tz\t1\t0\t0\t0\tz\t1\t7.93\t0\t0\n"
                 "1776\tz\t1\t0\t0\t0\tz\t1\t7.91\t0\t0\n"
                 "3345\tx\t-1\t0\t0\t0\tx\t1\t9.03\t0\t0\n"
                 "8171\tz\t1\t0\t0\t0\tz\t1\t7.91\t0\t0\n"
                 "41020\tz\t1\t0\t0\t0\tz\t1\t7.91\t0\t0\n"
                 "129550\tz\t1\t0\t0\t0\tz\t1\t7.89\t0\t0\n")

SPATIAL = {"wkid": 3070, "authority": "EPSG"}


def aero_stm_text():
    rows = "\n".join(f"\t\t\t{a:.4e} {b:.4e}" for a, b in AERO_WINDOWS)
    return ("System Begin\n\tName = Aerotest\n\tType = Time Domain\n"
            "\tTransmitter Begin\n\t\tNumberOfTurns = 5\n\t\tPeakCurrent = 397\n\t\tLoopArea = 115\n"
            "\t\tBaseFrequency = 90\n\t\tWaveFormCurrent Begin\n"
            "\t\t\t-1.9227e-03 0\n\t\t\t-0.9210e-03 1.0\n\t\t\t0 0\n\t\t\t3.6329e-03 0\n"
            "\t\tWaveFormCurrent End\n\t\tWaveformDigitisingFrequency = 1474560\n\tTransmitter End\n"
            "\tReceiver Begin\n\t\tNumberOfWindows = 34\n\t\tWindowWeightingScheme = AreaUnderCurve\n"
            f"\t\tWindowTimes Begin\n{rows}\n\t\tWindowTimes End\n\tReceiver End\n"
            "\tForwardModelling Begin\n\t\tOutputType = dB/dt\n\t\tXOutputScaling = 0\n"
            "\t\tYOutputScaling = 0\n\t\tZOutputScaling = 1\n\tForwardModelling End\nSystem End\n")


def aero_text():
    head = (["fid", "line", "flight", "x", "y", "ralt", "GALTF", "DEM_NP", "bheight", "magUf"]
            + [f"on[{i}]" for i in range(32)] + [f"off[{i}]" for i in range(34)]
            + ["TranOn", "TranSwitch", "TranOff", "TranPeak"])
    rows = []
    for r, (fx, fy) in enumerate([(589021.522, 4639208.397), (589021.364, 4639211.060)]):
        vals = ([str(354780 + r), "1010", "1", str(fx), str(fy),
                 "125.0", "1361.7", "1251.8", "72.0", "54696.1"]
                + [f"{100 + i}" for i in range(32)]
                + [f"{1000 + i}" for i in range(34)]
                + ["-0.0245", "0.9774", "1.9004", "99.48"])
        rows.append(" ".join(vals))
    return " ".join(head) + "\n" + "\n".join(rows) + "\n"


def resolve_text():
    head = ("Line fid Northing Easting DEM_elev Bheight "
            "I_380 Q_380 I_1776 Q_1776 I_3345 Q_3345 "
            "I_8171 Q_8171 I_41020 Q_41020 I_129550 Q_129550")
    rows = ("30010 30000 586852.29 4639119.38 1246.84 36.629 "
            "145.3 217.9 435.8 412.5 260.6 178.7 875.1 516.5 1502.7 405.7 1516.9 255.7\n"
            "30010 30000.1 586852.23 4639122.68 1246.71 37.012 "
            "145.7 217.2 436.5 410.2 257.9 178.1 871.1 513.6 1496.8 403.2 1509.6 252\n")
    return head + "\n" + rows


@pytest.fixture(scope="module")
def deliverables(tmp_path_factory):
    d = tmp_path_factory.mktemp("deliverables")
    (d / "Aeroquest.XYZ").write_text(aero_text())
    (d / "Aeroquest.stm").write_text(aero_stm_text())
    (d / "Morrill_Resolve.txt").write_text(resolve_text())
    (d / "Morrill_Resolve_System.stm").write_text(RESOLVE_TABLE)
    return d


def _fdem_stm(tmp_path):
    path = tmp_path / "system.stm"
    path.write_text(RESOLVE_TABLE)
    return str(path)


class TestQuickConvert:

    def test_aeroquest_shape(self, deliverables):
        tree = gspy.quick_convert(str(deliverables / "Aeroquest.XYZ"),
                                  str(deliverables / "Aeroquest.stm"), SPATIAL)

        data = tree["data/processed_data"]
        assert data["off"].dims == ("index", "gate_times")
        np.testing.assert_allclose(data["gate_times"].values[:2],
                                   [(4.4218e-05 + 7.1996e-05) / 2, (7.1995e-05 + 9.9773e-05) / 2])
        assert data["on"].dims == ("index", "on_channels")
        assert data["on_channels"].values.tolist() == list(range(32))
        assert "x" in data.coords and "y" in data.coords
        assert data["maguf"].dims == ("index",)
        assert data.attrs["structure"] == "tabular"
        assert data.attrs["instrument"] == "Aerotest"
        assert any(n.name == "tdem_system" for n in tree.subtree)

    def test_resolve_shape(self, deliverables):
        tree = gspy.quick_convert(str(deliverables / "Morrill_Resolve.txt"),
                                  str(deliverables / "Morrill_Resolve_System.stm"), 3070)

        data = tree["data/processed_data"]
        assert data["i"].dims == ("index", "frequency")
        assert data["q"].dims == ("index", "frequency")
        np.testing.assert_allclose(data["frequency"].values, [380, 1776, 3345, 8171, 41020, 129550])
        np.testing.assert_allclose(data["x"].values, [4639119.38, 4639122.68])
        np.testing.assert_allclose(data["y"].values, [586852.29, 586852.23])

    def test_out_writes_and_reopens(self, deliverables, tmp_path):
        out = str(tmp_path / "aeroquest.nc")
        gspy.quick_convert(str(deliverables / "Aeroquest.XYZ"),
                           str(deliverables / "Aeroquest.stm"), SPATIAL, out=out)

        data = gspy.open_datatree(out)["/survey/data/processed_data"]
        assert data["off"].shape == (2, 34)

    def test_no_spatial_ref_raises(self, deliverables):
        with pytest.raises(ValueError, match="spatial_ref"):
            gspy.quick_convert(str(deliverables / "Aeroquest.XYZ"),
                               str(deliverables / "Aeroquest.stm"), None)

    def test_missing_x_column_raises_naming_candidates(self, tmp_path):
        (tmp_path / "geo.txt").write_text("Line lon lat mag\n1 -88.1 44.2 51000\n")
        with pytest.raises(ValueError, match="x"):
            gspy.quick_convert(str(tmp_path / "geo.txt"), _fdem_stm(tmp_path), SPATIAL)

    def test_t_kwarg_becomes_the_t_coord(self, tmp_path):
        (tmp_path / "d.csv").write_text("fid,x,y,DateTime,v\n1,1.0,2.0,44216.7,5.0\n"
                                        "2,1.0,2.0,44216.8,6.0\n")
        tree = gspy.quick_convert(str(tmp_path / "d.csv"), _fdem_stm(tmp_path), SPATIAL, t="DateTime")
        assert "t" in tree["data/processed_data"].coords

    def test_metadata_file_wins_over_generated_units(self, deliverables):
        tree = gspy.quick_convert(str(deliverables / "Aeroquest.XYZ"),
                                  str(deliverables / "Aeroquest.stm"), SPATIAL,
                                  metadata_file={"variables": {"off": {"units": "T/s"}}})
        assert tree["data/processed_data"]["off"].attrs["units"] == "T/s"

    def test_mixed_case_group_placeholder_converts(self, tmp_path):
        (tmp_path / "m.csv").write_text("x,y,C_7,C_9\n1,2,5,6\n3,4,7,8\n")

        data = gspy.quick_convert(str(tmp_path / "m.csv"), _fdem_stm(tmp_path),
                                  SPATIAL)["data/processed_data"]

        assert data["c"].dims == ("index", "c_channels")

    def test_blank_float_cells_survive_as_nan(self, tmp_path):
        (tmp_path / "d.csv").write_text("fid,x,y,v\n1,1.0,2.0,\n2,1.0,2.0,3.0\n")
        tree = gspy.quick_convert(str(tmp_path / "d.csv"), _fdem_stm(tmp_path), SPATIAL)
        assert np.isnan(tree["data/processed_data"]["v"].values[0])
