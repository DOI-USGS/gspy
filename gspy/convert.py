"""Reading a delivered survey file and a .stm into a GS netCDF in one call."""
import re
from pathlib import Path

from .file_handlers import open_datafile
from .gs_dataset.System import System
from .gs_datatree.Survey import Survey
from .metadata.Metadata import Metadata

NUMBER = r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?"


def _number(text):
    """The number a suffix states, or None for a token that is not a finite number."""
    if text is None or not re.fullmatch(NUMBER, text):
        return None

    value = float(text)
    return value if value == value and abs(value) != float("inf") else None


def _numbered_groups(columns):
    """Split column headers into groups of numbered columns, as column_header_counts folds.

    Returns
    -------
    tuple of dict
        ``({stem: [(column, suffix_value), ...]}, {single_column: 1})``. A bracket
        suffix goes with its prefix however its contents read, matching the counts;
        a stem with a single column is not yet a group.

    """
    raw, singles = {}, {}
    for col in columns:
        if '[' in col:
            stem, _, rest = col.partition('[')
            value = _number(rest.rstrip(']')) if col.endswith(']') else None
        elif '_' in col:
            stem, _, token = col.rpartition('_')
            value = _number(token)
        else:
            stem, value = None, None

        if value is not None:
            raw.setdefault(stem, []).append((col, value))
        else:
            singles[col] = 1

    groups = {stem: cols for stem, cols in raw.items() if len(cols) > 1}
    for stem, cols in raw.items():
        if len(cols) == 1:
            singles[cols[0][0]] = 1

    return groups, singles


def _centers(dimension):
    """The numeric centers of a system dimension, or None if it has none."""
    values = dimension.get('centers', dimension.get('values'))
    if values is None:
        return None

    try:
        return [float(c) for c in values]
    except (TypeError, ValueError):
        return None


def _values_match(values, centers):
    """Whether the group's suffix values are exactly its dimension's centers.

    Delivered headers round gate times to a few significant figures, so each value
    must sit within 2 % of a distinct center, with every center claimed once. Equal
    cardinality is part of saying so: half a system's gates is another file.

    """
    if centers is None or len(centers) != len(values):
        return False

    claimed = set()
    for value in values:
        best = min(range(len(centers)), key=lambda i: abs(centers[i] - value) / max(abs(centers[i]), 1e-30))
        if best in claimed or abs(centers[best] - value) / max(abs(centers[best]), 1e-30) > 2e-2:
            return False
        claimed.add(best)

    return True


def _index_run(values):
    """Whether the suffixes are consecutive integers from 0 or 1 (in any order)."""
    ordered = sorted(values)
    for start in (0.0, 1.0):
        if all(abs(v - (start + i)) < 1e-9 for i, v in enumerate(ordered)):
            return True
    return False


def _placeholder(name, stem, centers):
    return {"standard_name": name, "long_name": f"{stem} channels", "units": "not_defined",
            "discrete": True, "centers": [float(c) for c in centers]}


def _assign_dimensions(groups, dimensions, overrides=None):
    """Give each column group the dimension its numbered columns describe.

    A group takes, in order: its ``overrides`` name (creating the dimension with the
    group's own suffix values if that name is new); the system dimension whose centers
    its values match; the unique system dimension of its length when its suffixes are
    a run of indices; or a created ``<stem>_channels`` dimension.

    Returns
    -------
    tuple of dict
        ``({stem: dimension_name}, {new_dimension_name: dimension_metadata})``.

    """
    assigned, created = {}, {}
    for stem, cols in groups.items():
        values = [v for _, v in cols]

        if overrides and stem in overrides:
            name = overrides[stem]
            if name not in dimensions:
                name = name.lower()
                if name not in dimensions:
                    created[name] = _placeholder(name, stem, values)
            assigned[stem] = name
            continue

        matches = [name for name, meta in dimensions.items() if _values_match(values, _centers(meta))]
        if len(matches) > 1:
            raise ValueError(f"The numbered columns of '{stem}' match the dimensions {', '.join(matches)} "
                             f"equally well; say which with dims={{'{stem}': '<dimension>'}}")
        if matches:
            assigned[stem] = matches[0]
            continue

        if _index_run(values):
            candidates = [name for name, meta in dimensions.items()
                          if len(_centers(meta) or []) == len(values)]
            if len(candidates) == 1:
                assigned[stem] = candidates[0]
                continue
            if len(candidates) > 1:
                raise ValueError(f"The {len(values)} numbered columns of '{stem}' fit the dimensions "
                                 f"{', '.join(candidates)} equally by length; "
                                 f"say which with dims={{'{stem}': '<dimension>'}}")

        # Lowercase as Tabular would: a stem like I must not create I_channels,
        # whose coordinate would land as i_channels and part company with the dim.
        name = f"{stem.lower()}_channels"
        assigned[stem] = name
        created[name] = _placeholder(name, stem, range(len(values)))

    return assigned, created


def _placeholder_meta(label):
    return {"standard_name": label, "long_name": label,
            "units": "not_defined", "missing_value": "not_defined"}


def _detect(columns, candidates, role):
    """The first column named as one of the coordinate delivery conventions."""
    lowered = {c.lower(): c for c in columns}
    for cand in candidates:
        if cand in lowered:
            return lowered[cand]

    raise ValueError(f"quick_convert could not find the {role} coordinate of {columns}; "
                     f"pass {role}='<column>' (looked for {', '.join(candidates)})")


def quick_convert(data, stm, spatial_ref, out=None, *, key='processed_data', container='data',
                  x=None, y=None, t=None, dims=None, metadata_file=None, system_name=None,
                  **read_kwargs):
    """Read a delivered tabular file and its .stm into a GS survey, in one call.

    The file's columns become variables as ``column_header_counts`` groups them,
    and every multi-column group takes the system dimension its header numbers
    describe: matched by value within rounding, then by unique index length, and
    failing both a created placeholder dimension it can be corrected later. The
    .stm supplies the system and its gate or frequency dimension; the file cannot
    speak for units or names, so they arrive 'not_defined' — pass a partial
    ``metadata_file`` to say more, or edit the returned tree. The result sits at
    ``/survey/{container}/{key}`` with the system beside it, and is written to
    ``out`` as netCDF when that is given.

    Parameters
    ----------
    data : str or pathlib.Path
        The tabular delivery, read by whichever handler recognizes it.
    stm : str, pathlib.Path, or dict
        The survey's .stm file, or ``{label: file}`` per moment, as in
        :meth:`gspy.System.metadata_from_stm`.
    spatial_ref : dict or int
        Required: a Spatial_ref definition dict, or an integer EPSG code.
        A delivery carries no CRS of its own for gspy to find.
    out : str, optional
        NetCDF path to write the survey to.
    key, container : str
        Where the dataset lands: ``/survey/{container}/{key}``.
    x, y : str, optional
        The easting and northing columns. Detected as ``x``/``easting`` and
        ``y``/``northing`` when not given.
    t : str, optional
        A time column, never guessed: the choice of date column is a fact
        about the delivery, not a pattern.
    dims : dict, optional
        ``{column_group: dimension}`` for a group whose numbers the .stm
        cannot answer for.
    metadata_file : str or dict, optional
        GSPy metadata merged over the generated metadata, and it wins.
    system_name : str, optional
        What to file the system under; ``tdem_system``/``fdem_system`` by default.
    read_kwargs
        Forwarded to the handler, e.g. ``sep``.

    Returns
    -------
    xarray.DataTree
        The survey node.

    See Also
    --------
    gspy.System.metadata_from_stm : what the .stm can say, and what it cannot

    """
    if spatial_ref is None:
        raise ValueError("quick_convert requires spatial_ref: a Spatial_ref dict "
                         "(e.g. {'wkid': 3070, 'authority': 'EPSG'}) or an integer EPSG code")
    if isinstance(spatial_ref, int) and not isinstance(spatial_ref, bool):
        spatial_ref = {"wkid": spatial_ref, "authority": "EPSG"}

    sys_md = System.metadata_from_stm(stm, name=system_name)
    name = next(iter(sys_md))

    file = open_datafile(data, metadata={}, **read_kwargs)
    columns = list(file.df.columns)

    coords = {"x": x or _detect(columns, ("x", "easting"), "x"),
              "y": y or _detect(columns, ("y", "northing"), "y")}
    if t is not None:
        coords["t"] = t
    for role, col in coords.items():
        if col not in columns:
            raise ValueError(f"the {role} coordinate column '{col}' is not a column of "
                             f"{file.filename}; its columns are {columns}")

    groups, singles = _numbered_groups([c for c in columns if c not in coords.values()])
    dimensions = sys_md[name].setdefault("dimensions", {})
    assigned, created = _assign_dimensions(groups, dimensions, dims)
    dimensions.update(created)

    variables = {stem: {**_placeholder_meta(stem), "dimensions": ["index", dim]}
                 for stem, dim in assigned.items()}
    for col in list(singles) + list(coords.values()):
        variables[col] = _placeholder_meta(col)
    if "t" in coords:
        variables[coords["t"]]["datum"] = "not_defined"

    source = Path(file.filename).name
    json_md = {"dataset_attrs": {"content": f"converted from {source}", "comment": "not_defined",
                                 "type": "data", "structure": "tabular",
                                 "mode": sys_md[name].get("mode", "not_defined"),
                                 "method": sys_md[name].get("method", "not_defined"),
                                 "instrument": sys_md[name].get("stm_name", "not_defined"),
                                 "property": "not_defined"},
               "coordinates": coords, "variables": variables}
    if metadata_file is not None:
        given = Metadata.read(metadata_file)

        # Metadata.merge updates one level deep, which would replace a generated
        # variable entry outright; merge the variables entry by entry instead so
        # a two-line file can fix one field of a channel.
        json_md = Metadata.merge(json_md, {k: v for k, v in given.items() if k != "variables"})
        for stem, entry in given.get("variables", {}).items():
            json_md["variables"][stem] = Metadata.merge(json_md["variables"].get(stem, {}), entry)

    survey = Survey.from_dict({"dataset_attrs": {"title": f"Survey converted from {source}",
                                                 "institution": "not_defined",
                                                 "source": source,
                                                 "history": "converted with gspy.quick_convert",
                                                 "references": "not_defined"},
                               "spatial_ref": spatial_ref})
    branch = survey.gs.add_container(container, content=f"converted from {source}")
    branch.gs.add(key, data=file, metadata_file=json_md, system=sys_md)

    if out is not None:
        survey.gs.to_netcdf(out)

    return survey
