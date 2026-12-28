# -*- coding: utf-8 -*-
"""
EVS Automation for Python

Allows for automation of Earth Volumetric Studio instances running on the same computer,
when the EVS instance has an appropriate license.

Created by: C Tech Development Corporation - https://ctech.com
"""

from contextlib import contextmanager
import packaging.version                      # Dep: packaging: https://github.com/pypa/packaging
import win32pipe, win32file, pywintypes       # Dep: pywin32
import winerror                               # Dep: pywin32
import winreg                                 # Dep: pywin32
import psutil                                 # Dep: psutil
import time
import json
import os
import subprocess
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import IntFlag, StrEnum
from typing import Any, NamedTuple, NotRequired, TypedDict

class CanceledByUser(Exception):
    """Raised when a script is canceled by the user"""
    pass

class Severity(StrEnum):
    """How serious a problem is. A member equals its text, such as 'error'."""
    ERROR = 'error'
    WARNING = 'warning'
    PENDING = 'pending'
    """An option that cannot be checked until a module has run"""

class ProblemSource(StrEnum):
    """What ran in EVS when a problem was reported. A member equals its text, such as 'this'."""
    THIS = 'this'
    """A call of this connection"""
    OTHER = 'other'
    """A call of another script or connection"""
    EVS = 'evs'
    """No call, such as a module that runs later because of one"""

class ProblemCode(StrEnum):
    """
    The kinds of problems. A member equals its text, such as 'not_found'. A later EVS can report a code that is not
    here, so the code of a Problem is a str to compare with these.
    """
    WRONG_FORM = 'wrong_form'
    """The value is of another type, or has none of the forms its schema allows"""
    UNKNOWN_NAME = 'unknown_name'
    """The value holds a name that it does not have"""
    MISSING_NAME = 'missing_name'
    """A name the value requires is absent"""
    NO_SUCH_OPTION = 'no_such_option'
    """The value is an index without an option"""
    OPTIONS_NOT_KNOWN = 'options_not_known'
    """The value is an index into options that are not known yet"""
    NOT_ACCEPTED = 'not_accepted'
    """The value has a right form, but EVS does not accept it"""
    NOT_FOUND = 'not_found'
    """There is no such module, port, category or property"""
    PRESENTATION_MODE = 'presentation_mode'
    """The property cannot be set in a presentation"""
    FILE = 'file'
    """A file was not found, was found elsewhere, or cannot be read"""
    MODULE = 'module'
    """A module cannot be loaded, or is deprecated"""
    CONNECTION = 'connection'
    """A connection cannot be made or removed"""
    MIGRATION = 'migration'
    """An application of an earlier version was not converted completely"""
    REPEATED_NAME = 'repeated_name'
    """A name is in the same place of an application more than once, so only the last one counts"""
    OTHER = 'other'
    """Anything else"""

@dataclass(frozen=True)
class Problem:
    """
    Something in an application or a call that EVS refused, changed or cannot check yet.

    Attributes:
        severity: how serious it is, a Severity
        code: the kind of problem, to compare with a ProblemCode
        text: the whole problem as text; the first line says what happened
        module: the name of the module, or an empty string
        port: the name of the port, or an empty string
        category: the category of the property, or an empty string
        property: the name of the property, or an empty string
        path: where in the value the problem is, such as 'Points[2].X'; empty for the whole value
        reason: why it happened, or an empty string when the text says it all
        suggestions: the names that were probably meant, the closest first
        count: how many entries of a list in the value have the same problem; path is that of the first
    """
    severity: Severity
    code: str
    text: str
    module: str
    port: str
    category: str
    property: str
    path: str
    reason: str
    suggestions: list[str]
    count: int

    def __str__(self) -> str:
        return f'{self.severity}: {self.text}'

@dataclass(frozen=True)
class ReportedProblem:
    """
    An error or warning EVS reported.

    Attributes:
        severity: how serious it is, a Severity
        source: what ran when it was reported, a ProblemSource
        text: the text, as in the output log
        time: when it was reported
    """
    severity: Severity
    source: ProblemSource
    text: str
    time: datetime

    def __str__(self) -> str:
        return f'{self.severity}: {self.text}'

class ProblemList[T](list[T]):
    """
    A list of problems. EVS gives a limited number of them.

    Attributes:
        total: the number of problems, also of those left out
        is_cut: whether some were left out
    """

    def __init__(self, problems: Iterable[T], total: int):
        super().__init__(problems)
        self.total: int = total

    @property
    def is_cut(self) -> bool:
        return self.total > len(self)

class EvsValueError(ValueError):
    """
    Raised when EVS refuses a value or part of a patch.

    Attributes:
        problems: a ProblemList of what is wrong
    """

    def __init__(self, message: str, problems: ProblemList[Problem]):
        super().__init__(message)
        self.problems: ProblemList[Problem] = problems

def _problem_list(raw: dict | None) -> ProblemList[Problem]:
    """Converts the problems of a response; none when it has none."""
    if raw is None:
        return ProblemList([], 0)
    return ProblemList([Problem(Severity(p['Severity']), p['Code'], p['Text'], p['Module'], p['Port'], p['Category'], p['Property'],
                                p['Path'], p['Reason'], p['Suggestions'], p['Count']) for p in raw['Problems']], raw['Total'])

class ProblemTracker:
    """
    Tracks the errors and warnings EVS reports from a moment on.

    Do not instantiate this class directly. Use :meth:`EvsProcess.track_problems`.
    """
    __slots__ = ('_proc', '_start', '_caller', '_end')

    def __init__(self, proc: 'EvsProcess'):
        self._proc = proc
        started = proc._newer_request('TrackProblems', 'track_problems')
        self._start = started['Start']
        self._caller = started['Caller']
        self._end = -1

    def __enter__(self) -> 'ProblemTracker':
        return self

    def __exit__(self, *_: Any) -> None:
        self._proc.wait_for_ready()
        self._end = self._proc._newer_request('TrackProblems', 'track_problems')['Start']

    def get_problems(self, source: ProblemSource | str | None = None) -> ProblemList[ReportedProblem]:
        """
        Wait until EVS is done processing, then get the errors and warnings it reported since the start, or up to the
        end of the with block. Calling it again returns the same ones and any new ones.

        The list has the number of all messages as total. EVS keeps the last 1000, so the oldest can be missing.

        Keyword Arguments:
        source -- a ProblemSource to get only the ones from there (optional)
            Defaults to all: modules that run later because of a call report as ProblemSource.EVS.

        Raises: ValueError when source is not a ProblemSource.
        """
        if source is not None:
            source = ProblemSource(source)
        if self._end < 0:
            self._proc.wait_for_ready()
        raw = self._proc._newer_request('GetTrackedProblems', 'get_problems', self._start, self._end, self._caller)
        problems = [ReportedProblem(Severity(p['Severity']), ProblemSource(p['Source']), p['Text'], datetime.fromisoformat(p['Time'])) for p in raw['Problems']]
        missing = raw['Total'] - len(problems)
        if source is not None:
            problems = [p for p in problems if p.source is source]
        return ProblemList(problems, len(problems) + missing)

class TemplateSetting(StrEnum):
    """
    The settings a template can keep, for save_application_template. A member equals its text, such as 'ZScale'.
    """
    APPLICATION_ORIGIN = 'ApplicationOrigin'
    FOOT_DEFINITION = 'FootDefinition'
    BOOKMARKS = 'Bookmarks'
    PYTHON_ASSETS = 'PythonAssets'
    Z_SCALE = 'ZScale'
    EXPLODE = 'Explode'
    OUTPUT_QUALITY = 'OutputQuality'
    APPLICATION_INFORMATION = 'ApplicationInformation'
    APPLICATION_COLORS = 'ApplicationColors'
    VIEWER_CAMERA = 'ViewerCamera'
    DATA_SETTINGS = 'DataSettings'
    """Sizes, positions and ranges that modules take from their data"""

class TemplateFileUsage(TypedDict):
    """A property a file of a template was used in"""
    Module: NotRequired[str]
    """The name of the module; absent for the application properties"""
    Category: str
    Property: str
    Index: NotRequired[int]
    """The place in a list of files; absent for a single file"""

class TemplateSlot(TypedDict):
    """A file a template does not keep, and asks for when it is opened"""
    Id: str
    Description: str
    """What the user is asked for"""
    OriginalFile: str
    """The name of the file, without its folder"""
    Filter: str
    """The file dialog filter; empty for any file"""
    Usages: list[TemplateFileUsage]

class TemplateInformation(TypedDict):
    """What save_application_template wrote"""
    Version: int
    Instructions: str
    Slots: list[TemplateSlot]
    ResetItems: list[str]
    """The settings not kept, by the text of their TemplateSetting"""
    KeptModuleSettings: list[str]
    ResetModuleSettings: list[str]
    """The module settings not kept"""

class ApplicationInformation(TypedDict):
    """Basic information about the current application"""
    Author: str
    Organization: str
    Filename: str
    ExecutingScript: str | None
    """The file of the running script; empty when none runs, None when it is not saved yet"""

class ModulePosition(NamedTuple):
    """The position of a module in the Application window"""
    x: int
    y: int

class InterpolationMethod(IntFlag):
    """Enumeration describing interpolation methods used by EVS"""
    Step = 1
    Linear = 2
    LinearLog = 4
    Cosine = 8
    CosineLog = 16

def _set_or_find_pid(pid):
    process = None
    if pid == -1:
        for proc in psutil.process_iter():
            if proc.name() == "EarthVolumetricStudio.exe":
                process = proc
        if process == None:
            raise ValueError('EVS Process not found. Please specify Process ID or guarantee that EVS is already running.')
    else:
        try:
            process = psutil.Process(pid)
        except:
            raise ValueError('Invalid Process ID specified. EVS Process not found.')

    return process.pid

def find_install_path(preferred_version: str | None = None, prefer_development: bool = False) -> str:
    """Return the root installation folder of an installed EVS version.

    Searches the Windows registry for EVS installations and returns the
    root directory (e.g. ``C:\\\\Program Files\\\\C Tech\\\\EVS 2026.3``).

    Args:
        preferred_version: A specific version string to look for (e.g. ``"2026.3.0.0"``).
            If found, that version is returned. Otherwise falls back to the
            newest installed version.
        prefer_development: If True and a Development build is installed,
            return its path instead of the latest release version.

    Returns:
        The root installation path as a string.

    Raises:
        ValueError: If no EVS installation is found in the registry.
    """
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\C Tech Development Corporation") as ct_key:
        max_version = packaging.version.Version("1.0.0.0")
        max_version_key_name = ''
        for i in range(0, winreg.QueryInfoKey(ct_key)[0]):
            skey_name = winreg.EnumKey(ct_key, i)
            if skey_name.startswith('Earth Volumetric Studio '):
                version = skey_name.replace('Earth Volumetric Studio ','')
                if version == 'Development':
                    if prefer_development:
                        with winreg.OpenKey(ct_key, skey_name) as version_key:
                            return winreg.QueryValueEx(version_key, "Path")[0]
                    else:
                        continue
                else:
                    try:
                        v = packaging.version.Version(version)
                    except packaging.version.InvalidVersion:
                        # Another product, such as the preview handlers
                        continue
                    if version == preferred_version:
                        max_version = v
                        max_version_key_name = skey_name
                        break
                    elif v > max_version:
                        max_version = v
                        max_version_key_name = skey_name
        if max_version.major > 1:
            with winreg.OpenKey(ct_key, max_version_key_name) as version_key:
                return winreg.QueryValueEx(version_key, "Path")[0]
    raise ValueError('EVS Installation Not Found')

def _find_evs_version_path(preferred_version = None, prefer_development = False):
    path = find_install_path(preferred_version, prefer_development)
    return os.path.join(path, 'bin', 'system')

def _find_evs_executable_path(preferred_version = None, prefer_development = False):
    folder = _find_evs_version_path(preferred_version, prefer_development)
    exe = os.path.join(folder, 'EarthVolumetricStudio.exe')
    if os.path.exists(exe):
        return exe

    raise ValueError('EVS Installation Not Found')



class FieldData:
    """
    Represents one node or cell data component of a field.

    Attributes
    ----------
    name : str
        The name of the data
    units : str
        The data units
    is_log : bool
        Flag indicating that this data is treated using log processing
    component_count : int
        Number of components per value (1 for scalar, 3 for vector, etc.)
    values : list[float | tuple[float, ...]]
        The data values. Scalar data is a flat list, vector data is a list of tuples.
    """
    __slots__ = ('name', 'units', 'is_log', 'component_count', 'values')

    def __init__(self, raw: dict):
        self.name: str = raw['Name']
        self.units: str = raw['Units']
        self.is_log: bool = raw['IsLog']
        self.component_count: int = raw['ComponentCount']
        flat_values: list[float] = raw['Values']
        if self.component_count == 1:
            self.values: list[float | tuple[float, ...]] = flat_values
        else:
            nc = self.component_count
            self.values = [tuple(flat_values[i:i+nc]) for i in range(0, len(flat_values), nc)]


_FIELD_CHUNK_SIZE = 100_000
"""Number of items (points or values) to fetch per pipe call when reading field data.
Each chunk serializes to roughly 1.5–4.5 MB of JSON depending on component count,
keeping memory usage and pipe transfer sizes manageable for large fields."""


class FieldInfo:
    """
    Represents a field, allowing it to be read from Python via external automation.

    Note: Should be used within a with statement. Alternatively, manually call close().

    Attributes
    ----------
    number_coordinates : int
        The number of coordinates in the field
    number_cells : int
        The number of cells in the field
    number_node_data : int
        The number of node data components in the field
    number_cell_data : int
        The number of cell data components in the field
    coordinate_units : str
        The units used for the coordinates
    coordinates : list[tuple[float,float,float]]
        The list of (x,y,z) coordinate tuples for nodes, loaded lazily
    cell_centers : list[tuple[float,float,float]]
        The list of (x,y,z) coordinate tuples for cell centers, loaded lazily

    Methods
    -------
    get_node_data(index):
        Gets the node data component at the specified index
    get_cell_data(index):
        Gets the cell data component at the specified index
    close():
        Marks the FieldInfo as closed
    """
    __slots__ = ('_proc', '_module', '_port', '_summary', '_coordinates', '_cell_centers', '_closed')

    def __init__(self, proc: 'EvsProcess', module: str, port: str):
        self._proc = proc
        self._module = module
        self._port = port
        self._summary = proc._internal_request("GetFieldSummary", module, port)
        self._coordinates: list[tuple[float,float,float]] | None = None
        self._cell_centers: list[tuple[float,float,float]] | None = None
        self._closed = False

    def __enter__(self) -> 'FieldInfo':
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def _check_closed(self):
        if self._closed:
            raise ValueError('FieldInfo has been closed')

    @property
    def number_coordinates(self) -> int:
        """The number of coordinates in the field"""
        return self._summary['NumberOfCoordinates']

    @property
    def number_cells(self) -> int:
        """The number of cells in the field"""
        return self._summary['NumberOfCells']

    @property
    def number_node_data(self) -> int:
        """The number of node data components in the field"""
        return self._summary['NumberOfNodeData']

    @property
    def number_cell_data(self) -> int:
        """The number of cell data components in the field"""
        return self._summary['NumberOfCellData']

    @property
    def coordinate_units(self) -> str:
        """The units used for the coordinates"""
        return self._summary['CoordinateUnits']

    def _fetch_point_data(self, method: str, total: int) -> list[tuple[float,float,float]]:
        """Fetches 3D point data (coordinates or cell centers) in chunks."""
        if total <= _FIELD_CHUNK_SIZE:
            raw = self._proc._internal_request(method, self._module, self._port)
            return [tuple(raw[i:i+3]) for i in range(0, len(raw), 3)]

        points: list[tuple[float,float,float]] = []
        offset = 0
        while offset < total:
            count = min(_FIELD_CHUNK_SIZE, total - offset)
            raw = self._proc._internal_request(method, self._module, self._port, offset, count)
            points.extend(tuple(raw[i:i+3]) for i in range(0, len(raw), 3))
            offset += count
        return points

    @property
    def coordinates(self) -> list[tuple[float,float,float]]:
        """The list of (x,y,z) coordinate tuples for nodes, loaded lazily"""
        self._check_closed()
        if self._coordinates is None:
            self._coordinates = self._fetch_point_data("GetFieldCoordinates", self.number_coordinates)
        return self._coordinates

    @property
    def cell_centers(self) -> list[tuple[float,float,float]]:
        """The list of (x,y,z) coordinate tuples for cell centers, loaded lazily"""
        self._check_closed()
        if self._cell_centers is None:
            self._cell_centers = self._fetch_point_data("GetFieldCellCenters", self.number_cells)
        return self._cell_centers

    def _fetch_data_component(self, method: str, index: int, total_values: int) -> FieldData:
        """Fetches a data component (node or cell) in chunks if needed."""
        if total_values <= _FIELD_CHUNK_SIZE:
            raw = self._proc._internal_request(method, self._module, self._port, index)
            return FieldData(raw)

        # Fetch in chunks — each response includes metadata + sliced Values
        all_values: list[float] = []
        metadata: dict | None = None
        offset = 0
        while offset < total_values:
            count = min(_FIELD_CHUNK_SIZE, total_values - offset)
            raw = self._proc._internal_request(method, self._module, self._port, index, offset, count)
            if metadata is None:
                metadata = raw
            all_values.extend(raw['Values'])
            offset += count
        metadata['Values'] = all_values
        return FieldData(metadata)

    def get_node_data(self, index: int) -> FieldData:
        """
        Gets the node data component at the specified index, including all values.

        For large fields (>100K nodes), values are fetched in chunks transparently.

        Keyword Arguments:
        index -- the zero-based index of the node data component (required)

        Raises
        ------
        ValueError
            If the index is out of range or the FieldInfo is closed
        """
        self._check_closed()
        if index < 0 or index >= self.number_node_data:
            raise ValueError('Node data index out of range')
        return self._fetch_data_component("GetFieldNodeData", index, self.number_coordinates)

    def get_cell_data(self, index: int) -> FieldData:
        """
        Gets the cell data component at the specified index, including all values.

        For large fields (>100K cells), values are fetched in chunks transparently.

        Keyword Arguments:
        index -- the zero-based index of the cell data component (required)

        Raises
        ------
        ValueError
            If the index is out of range or the FieldInfo is closed
        """
        self._check_closed()
        if index < 0 or index >= self.number_cell_data:
            raise ValueError('Cell data index out of range')
        return self._fetch_data_component("GetFieldCellData", index, self.number_cells)

    def close(self) -> None:
        """Marks the FieldInfo as closed."""
        self._closed = True


class EvsProcess:
    """A connection to a running Earth Volumetric Studio process.

    Do not instantiate this class directly. Use :func:`start_new` or
    :func:`connect_to_existing` to obtain an instance.
    """

    _bufferSize = 8192 * 8
    def __init__(self, pid, timeout):
        self.__handle = None
        self.__pid = pid
        # Give up to 5 seconds for process to start listening
        attempts_remaining = 5
        pipeName = f'\\\\.\\pipe\\EVS_{self.__pid}'
        while attempts_remaining > 0:

            try:
                self.__handle = win32file.CreateFile(
                        pipeName,
                        win32file.GENERIC_READ | win32file.GENERIC_WRITE,
                        0,
                        None,
                        win32file.OPEN_EXISTING,
                        0,
                        None
                    )
                break
            except:
                time.sleep(1)
                pass

        attempts_remaining = timeout
        success = False
        while attempts_remaining > 0:
            res = win32pipe.SetNamedPipeHandleState(self.__handle, win32pipe.PIPE_READMODE_MESSAGE, None, None)
            if res == 0:
                time.sleep(1)
                attempts_remaining = attempts_remaining - 1
            else:
                success = True
                break

        if not success:
            raise ValueError('Invalid Process ID specified. EVS Process not found or connection refused.')

    def __write(self, msg):
        win32file.WriteFile(self.__handle, (msg + "\n").encode('utf-8'))

    def __read(self):
        (result, resp) = win32file.ReadFile(self.__handle, self._bufferSize)
        parts = [resp]
        while result == winerror.ERROR_MORE_DATA:
            (result, resp) = win32file.ReadFile(self.__handle, self._bufferSize)
            parts.append(resp)
        return b''.join(parts).decode('utf-8')

    def __send_json(self, pyobj):
        msg = json.dumps(pyobj)
        self.__write(msg)

    def __recv_json(self):
        msg = self.__read()
        return json.loads(msg)

    def __request(self, method, *args):
        self.__send_json({"method": method, "args": args})
        msg = self.__recv_json()
        return msg

    def __build_result(self, method, *args):
        return self.__result(self.__request(method, *args))

    @staticmethod
    def __result(res):
        """
        Gets the value of a response, or raises its error; EVS gives the problems of a value it refused.
        """
        if res['Success']:
            return res['Value']
        if res.get('Problems') is not None:
            raise EvsValueError(res['Error'], _problem_list(res['Problems']))
        raise ValueError(res['Error'])

    def __build_newer_result(self, method, call, *args):
        """
        Like __build_result, for a request that older EVS versions do not know: their refusal is turned into an
        error that names the call.
        """
        res = self.__request(method, *args)
        if res['Success']:
            return res['Value']
        if res['Error'] in ('Unknown request.', 'Wrong number of arguments'):
            raise ValueError(f"{call} is not supported by this version of EVS. Update EVS to use it.")
        raise ValueError(res['Error'])

    @staticmethod
    def __module_list(modules):
        """
        Normalizes a module argument: None for all modules, otherwise a list of module names.
        """
        if modules is None:
            return None
        if isinstance(modules, str):
            return [modules]
        return list(modules)

    def _internal_request(self, method, *args):
        """Internal method for use by helper classes like FieldInfo. Not part of the public API."""
        return self.__build_result(method, *args)

    def _newer_request(self, method, call, *args):
        """Internal method for use by helper classes like ProblemTracker. Not part of the public API."""
        return self.__build_newer_result(method, call, *args)

    def get_api_version(self) -> float:
        """
        Ask EVS for the API Version being used.
        """
        return self.__build_result("Version")

    def wait_for_ready(self) -> str:
        """
        Wait until EVS is done processing. This is recommended after all initial
        connections and any load application or run script calls.
        """
        return self.__build_result("WaitForReady")

    def shutdown(self) -> str:
        """
        Ask EVS to shut down.
        """
        return self.__build_result("Shutdown")

    def close(self) -> bool:
        """
        Close the connection to EVS.
        """
        if (self.__handle == None):
            return False

        self.__handle.close()
        self.__handle = None
        self.__pid = None
        return True

    def new_application(self) -> str:
        """
        Clear the current network and reset to a blank application with default
        application properties and a viewer module.
        """
        return self.__build_result("NewApplication")

    def load_application(self, application_file: str | os.PathLike[str], paused: bool = False) -> str:
        """
        Load an application within EVS.

        Keyword Arguments:
        application_file -- the full path to the .evs application (required)
        paused -- whether to open the application with its modules paused, the same as Open Paused (optional)
            Defaults to False. Call resume_modules and update_modules to run them later.

        Call get_load_problems afterwards to see what was refused or is missing.
        """
        application_file = os.fspath(application_file)
        if paused:
            return self.__build_newer_result("LoadApplication", "load_application(paused=True)", application_file, True)
        return self.__build_result("LoadApplication", application_file)

    def get_load_problems(self) -> ProblemList[Problem]:
        """
        Get what went wrong when the application was last opened, as Problem objects: values that were refused or only
        partly used, files that were not found, connections that were not made, and options that cannot be checked
        until a module has run. Also says why a file could not be opened. Empty for a new application.
        """
        return _problem_list(self.__build_newer_result("GetLoadProblems", "get_load_problems"))

    def track_problems(self) -> ProblemTracker:
        """
        Start to track the errors and warnings EVS reports, such as those of modules that run because of a changed
        setting.

            with evs.track_problems() as tracker:
                evs.set_module('volumetrics', 'Processing Settings', 'Soil Density', 1.8)
            for problem in tracker.get_problems():
                print(problem)

        Also works without with; get_problems then returns everything up to now.
        """
        return ProblemTracker(self)

    def save_application(self, application_file: str | os.PathLike[str]) -> bool:
        """
        Save the current application within EVS.

        Keyword Arguments:
        application_file -- the full path to save the .evs application to (required)
        """
        return self.__build_result("SaveApplication", os.fspath(application_file))

    def save_application_template(self, template_file: str | os.PathLike[str], keep_files: Sequence[str] | None = None,
                                  keep_settings: Sequence[TemplateSetting | str] | None = None, prompts: dict[str, str] | None = None,
                                  instructions: str | None = None,
                                  keep_module_settings: Sequence[str] | None = None) -> TemplateInformation:
        """
        Save a copy of the current application as a template to reuse with other data, the same as Save as
        Template in EVS. The current application is not changed. Any argument left as None takes the default
        of the Save as Template window. Requires an EVS version that has Save as Template.

        To use a template with new data, load it with load_application (the files it does not keep load
        empty), then set the file properties of its modules.

        Keyword Arguments:
        template_file -- the full path of the .evs template to write (required)
        keep_files -- the files the template keeps, as the application references them or as packaged
            ('package://name'); every other file is asked for when the template is opened. Packaged files no
            module names are also kept while a packaged time control file is kept. None keeps Python scripts
            and files of the application properties only; [] keeps none
        keep_settings -- the settings the template keeps, as TemplateSetting; every other setting loads at its
            default. None keeps all but APPLICATION_ORIGIN, FOOT_DEFINITION, BOOKMARKS, APPLICATION_INFORMATION,
            VIEWER_CAMERA and DATA_SETTINGS; [] keeps none
        prompts -- the text shown when the template is opened, by file not kept (optional); a file without
            one is asked for by its type, such as 'Analytical File'
        instructions -- the instructions shown when the template is opened (optional)
        keep_module_settings -- the subsetting levels, and the things made at the site of the data such as
            drawn lines, that the template keeps, by module and property: 'plume: Subsetting Level',
            'intersection: Subset List#2' for the second entry of a list, or 'draw lines: Line List'. Every
            other level is calculated from the new data, and the other things are left out. None keeps the
            levels of Layer Thickness, Thickness and Depth and of data that is not known, and the things of a
            module whose files are all kept; [] keeps none. Only levels that have been set, and lists that are
            not empty, can be named. Requires an EVS version that knows this option; an older one refuses it

        Returns: The template information written, a TemplateInformation: Version, Instructions, Slots (each file not
        kept and where it was used), ResetItems (the settings not kept), and KeptModuleSettings and
        ResetModuleSettings (the module settings kept and not kept).

        Raises: ValueError when an option is not valid or the template could not be saved.
        """
        options = {key: value for key, value in (('keep_files', keep_files), ('keep_settings', keep_settings),
                                                 ('prompts', prompts), ('instructions', instructions),
                                                 ('keep_module_settings', keep_module_settings))
                   if value is not None}
        return self.__build_result("SaveApplicationTemplate", os.fspath(template_file), json.dumps(options))

    def execute_python_script(self, script_file: str | os.PathLike[str]) -> str:
        """
        Execute a python script within EVS.

        Keyword Arguments:
        script_file -- the full path to the .py script (required)
        """
        return self.__build_result("ExecuteScript", os.fspath(script_file))

    def get_application_info(self) -> ApplicationInformation:
        """
        Gets basic information about the current application.

        Returns: dict with keys Author, Organization, Filename, ExecutingScript
        """
        return self.__build_result("GetApplicationInformation")

    def get_module(self, module: str, category: str, property: str) -> Any:
        """
        Get a property value from a module within the application.

        Keyword Arguments:
        module -- the name of the module (required)
        category -- the category of the property (required)
        property -- the name of the property to read (required)

        Raises: EvsValueError when a name is wrong; its problems say which, with names that are close.
        """
        return self.__build_result("GetValue", module, '', category, property, False)

    def get_module_extended(self, module: str, category: str, property: str) -> Any:
        """
        Get an extended property value from a module within the application.

        Keyword Arguments:
        module -- the name of the module (required)
        category -- the category of the property (required)
        property -- the name of the property to read (required)

        Raises: EvsValueError when a name is wrong; its problems say which, with names that are close.
        """
        return self.__build_result("GetValue", module, '', category, property, True)

    def get_port(self, module: str, port: str, category: str, property: str) -> Any:
        """
        Get a value from a port in a module within the application.

        Keyword Arguments:
        module -- the name of the module (required)
        port -- the name of the port (required)
        category -- the category of the property (required)
        property -- the name of the property to read (required)

        Raises: EvsValueError when a name is wrong; its problems say which, with names that are close.
        """
        return self.__build_result("GetValue", module, port, category, property, False)

    def get_port_extended(self, module: str, port: str, category: str, property: str) -> Any:
        """
        Get an extended value from a port in a module within the application.

        Keyword Arguments:
        module -- the name of the module (required)
        port -- the name of the port (required)
        category -- the category of the property (required)
        property -- the name of the property to read (required)

        Raises: EvsValueError when a name is wrong; its problems say which, with names that are close.
        """
        return self.__build_result("GetValue", module, port, category, property, True)

    def set_module(self, module: str, category: str, property: str, value: Any) -> None:
        """
        Set a property value on a module within the application.

        Keyword Arguments:
        module -- the name of the module (required)
        category -- the category of the property (required)
        property -- the name of the property to set (required)
        value -- the new value for the property (required)

        Raises: EvsValueError when EVS refuses the value; its problems say why.
        """
        self.__build_result("SetValue", module, '', category, property, value)

    def set_module_interpolated(self, module: str, category: str, property: str, start_value: Any, end_value: Any, percent: float, interpolation_method: InterpolationMethod = InterpolationMethod.Linear) -> None:
        """
        Set a property value by interpolating between two values in a module within the application.

        Keyword Arguments:
        module -- the name of the module (required)
        category -- the category of the property (required)
        property -- the name of the property to set (required)
        start_value -- the start value for the interpolation (required)
        end_value -- the end value for the interpolation (required)
        percent -- the percentage along the interpolation from the start to end value (required)
        interpolation_method -- the type of interpolation to perform (optional)
            Defaults to InterpolationMethod.Linear
        """
        self.__build_result("SetValueInterpolated", module, '', category, property, start_value, end_value, percent, int(interpolation_method))

    def set_port(self, module: str, port: str, category: str, property: str, value: Any) -> None:
        """
        Set a property value on a port in a module within the application.

        Keyword Arguments:
        module -- the name of the module (required)
        port -- the name of the port (required)
        category -- the category of the property (required)
        property -- the name of the property to set (required)
        value -- the new value for the property (required)

        Raises: EvsValueError when EVS refuses the value; its problems say why.
        """
        self.__build_result("SetValue", module, port, category, property, value)

    def set_port_interpolated(self, module: str, port: str, category: str, property: str, start_value: Any, end_value: Any, percent: float, interpolation_method: InterpolationMethod = InterpolationMethod.Linear) -> None:
        """
        Set a property value by interpolating between two values in a port in a module within the application.

        Keyword Arguments:
        module -- the name of the module (required)
        port -- the name of the port (required)
        category -- the category of the property (required)
        property -- the name of the property to set (required)
        start_value -- the start value for the interpolation (required)
        end_value -- the end value for the interpolation (required)
        percent -- the percentage along the interpolation from the start to end value (required)
        interpolation_method -- the type of interpolation to perform (optional)
            Defaults to InterpolationMethod.Linear
        """
        self.__build_result("SetValueInterpolated", module, port, category, property, start_value, end_value, percent, int(interpolation_method))

    def connect(self, starting_module: str, starting_port: str, ending_module: str, ending_port: str) -> bool:
        """
        Connect two modules in the application.

        Keyword Arguments:
        starting_module -- the starting module (required)
        starting_port -- the port on the starting module (required)
        ending_module -- the ending module (required)
        ending_port -- the port on the ending module (required)
        """
        self.__build_result("Connect", starting_module, starting_port, ending_module, ending_port)
        return True

    def disconnect(self, starting_module: str, starting_port: str, ending_module: str, ending_port: str) -> bool:
        """
        Disconnect two modules in the application.

        Keyword Arguments:
        starting_module -- the starting module (required)
        starting_port -- the port on the starting module (required)
        ending_module -- the ending module (required)
        ending_port -- the port on the ending module (required)
        """
        self.__build_result("Disconnect", starting_module, starting_port, ending_module, ending_port)
        return True

    def delete_module(self, module: str) -> bool:
        """
        Delete a module from the application.

        Keyword Arguments:
        module -- the module to delete (required)
        """
        self.__build_result("DeleteModule", module)
        return True

    def instance_module(self, module: str, suggested_name: str, x: int, y: int) -> str:
        """
        Instances a module in the application.

        Keyword Arguments:
        module -- the module to instance (required)
        suggested_name -- the suggested name for the module to instance (required)
        x -- the x coordinate (required)
        y -- the y coordinate (required)

        Returns: The name of the instanced module
        """
        return self.__build_result("InstanceModule", module, suggested_name, x, y)

    def get_module_position(self, module: str) -> ModulePosition:
        """
        Gets the position of a module.

        Keyword Arguments:
        module -- the module (required)

        Returns: A ModulePosition, the (x, y) tuple with the names x and y
        """
        result = self.__build_result("GetModulePosition", module)
        return ModulePosition(int(result['X']), int(result['Y']))

    def pause_modules(self, modules: str | Iterable[str] | None = None) -> list[str]:
        """
        Pauses modules, the same as Pause Modules. A paused module does not run when its settings or input change;
        it is shown as out of date instead. Modules that cannot be paused (those without an Execute button) are skipped.

        Keyword Arguments:
        modules -- the name of a module, or a list of module names (optional)
            Defaults to None, which pauses all modules.

        Returns: The names of the modules that were paused by this call
        """
        names = self.__module_list(modules)
        if names is not None and len(names) == 0:
            return []
        return self.__build_newer_result("PauseModules", "pause_modules", *(names or []))

    def resume_modules(self, modules: str | Iterable[str] | None = None) -> list[str]:
        """
        Resumes paused modules, the same as Resume Modules. Resuming runs nothing: call update_modules to bring the
        resumed modules up to date.

        Keyword Arguments:
        modules -- the name of a module, or a list of module names (optional)
            Defaults to None, which resumes all paused modules.

        Returns: The names of the modules that were resumed by this call
        """
        names = self.__module_list(modules)
        if names is not None and len(names) == 0:
            return []
        return self.__build_newer_result("ResumeModules", "resume_modules", *(names or []))

    def update_modules(self, modules: str | Iterable[str] | None = None) -> list[str]:
        """
        Runs the modules that are out of date, the same as Update Modules, and returns when they have run. Paused
        modules are run once and stay paused.

        Keyword Arguments:
        modules -- the name of a module, or a list of module names (optional)
            Defaults to None, which updates all modules. When modules are named, the out-of-date modules upstream
            of them are run as well.

        Returns: The names of the modules that are still out of date (empty when all are up to date)
        """
        names = self.__module_list(modules)
        if names is not None and len(names) == 0:
            return []
        return self.__build_newer_result("UpdateModules", "update_modules", *(names or []))

    def get_paused_modules(self) -> list[str]:
        """
        Gets the names of the modules that are paused.
        """
        return self.__build_newer_result("GetPausedModules", "get_paused_modules")

    def get_out_of_date_modules(self) -> list[str]:
        """
        Gets the names of the modules that are out of date (shown in orange).
        """
        return self.__build_newer_result("GetOutOfDateModules", "get_out_of_date_modules")

    def can_pause_module(self, module: str) -> bool:
        """
        Returns true if a module can be paused, which is when it has an Execute button.

        Keyword Arguments:
        module -- the name of the module (required)
        """
        return self.__build_newer_result("CanPauseModule", "can_pause_module", module)

    def refresh(self) -> None:
        """
        Refreshes the viewer and processes all mouse and keyboard actions in the application. Potentially unsafe operation.
        """
        self.__build_result("Refresh")

    def get_network_contents(self, *module_names: str) -> Any:
        """
        Get the settings of the current application that differ from the defaults, with full file paths.

        Keyword Arguments:
        *module_names -- optional module display names to filter to specific modules.
            Pass no arguments to get all modules and application properties.
            Pass 'Application Properties' or 'application_properties' to get only application properties.
        """
        return self.__build_newer_result("GetNetworkContents", "get_network_contents", *module_names)

    def patch_network_contents(self, patch_json: str | dict[str, Any]) -> ProblemList[Problem]:
        """
        Apply a partial JSON update to the running network. Sets only the properties present
        in the JSON without clearing or reloading the network. All changes (properties,
        connections, disconnections) are batched in a single bulk update: the modules wait until all of
        them are made, and then run once. An option or a range that is only right after that run is
        used then, which runs the modules it affects again.

        The patch JSON should use the same structure as get_network_contents output:
        {
            "ApplicationProperties": { "Properties": { "Category": { "Property": value } } },
            "Modules": { "module_name": { "Properties": { ... }, "Renderables": { ... } } },
            "AddConnections": [
                { "FromModule": "mod_a", "FromPort": "out", "ToModule": "mod_b", "ToPort": "in" }
            ],
            "RemoveConnections": [
                { "FromModule": "mod_a", "FromPort": "out", "ToModule": "mod_b", "ToPort": "in" }
            ]
        }

        Keyword Arguments:
        patch_json -- JSON string or dict containing the properties to update (required)

        Returns: A ProblemList of the options that cannot be checked yet, such as those of a paused module;
        usually empty.

        Raises: EvsValueError when something in the patch was refused; its problems say what. Everything else
        in the patch is applied.
        """
        if isinstance(patch_json, dict):
            patch_json = json.dumps(patch_json)
        res = self.__request("PatchNetworkContents", patch_json)
        self.__result(res)
        return _problem_list(res.get('Problems'))

    def get_field_info(self, module: str, port: str) -> 'FieldInfo':
        """
        Gets a FieldInfo for a given port specified by a module and port.

        Note: Should be used within a with statement (recommended) or call close() manually.

        Keyword Arguments:
        module -- the name of the module (required)
        port -- the name of the port containing a field to read (required)

        Example:
            with evs.get_field_info('kriging_3d', 'field_out') as field:
                print(field.number_coordinates)
                for i in range(field.number_node_data):
                    data = field.get_node_data(i)
                    print(f'{data.name}: {len(data.values)} values')
        """
        return FieldInfo(self, module, port)

    def import_asset(self, name: str) -> None:
        """
        Not available in external automation. Use standard Python imports instead.
        """
        raise NotImplementedError("import_asset is not available in external automation. Use standard Python imports instead.")

    def get_export_stage(self) -> None:
        """
        Not available in external automation. Export stages are only accessible from scripts running inside EVS.
        """
        raise NotImplementedError("get_export_stage is not available in external automation. Export stages are only accessible from scripts running inside EVS.")

    def is_module_executed(self) -> bool:
        """
        Always returns False. External automation scripts are never executed by a module.
        Included for compatibility with EVS internal scripting.
        """
        return False

    def get_modules(self) -> list[str]:
        """
        Gets a list of all module names in the application.

        Returns: List of modules by name
        """
        return self.__build_result("GetModules")

    def get_module_type(self, module: str) -> str:
        """
        Gets the type of a module given its name.

        Keyword Arguments:
        module -- the name of the module (required)
        """
        return self.__build_result("GetModuleType", module)

    def rename_module(self, module: str, suggested_name: str) -> str:
        """
        Renames a module, and returns the new name.

        Keyword Arguments:
        module -- the name of the module to rename (required)
        suggested_name -- the suggested name of the module after renaming (required)

        Returns: The new name of the module
        """
        return self.__build_result("RenameModule", module, suggested_name)

    def test(self, assertion: bool, error_on_fail: str) -> bool:
        """
        Asserts that a condition is true.

        Keyword Arguments:
        assertion -- True or False
        error_on_fail -- the message to raise as an error when assertion is False
        """
        if not assertion:
            raise ValueError(error_on_fail)
        return assertion

    def check_cancel(self) -> None:
        """
        Checks to see whether a user cancelation request has occurred.
        Will stop the script at that point by raising a CanceledByUser exception if it has.
        """
        canceled = self.__build_result("CheckCancel")
        if canceled:
            raise CanceledByUser("Script canceled by user.")

    def sigfig(self, number: float, digits: int) -> float:
        """
        Converts a number to have a specified number of significant figures.

        Keyword Arguments:
        number -- the value (required)
        digits -- the number of significant digits (required)
        """
        return self.__build_result("SigFig", number, digits)

    def format_number(self, number: float, digits: int = 6, include_thousands_separators: bool = True, preserve_trailing_zeros: bool = False) -> str:
        """
        Converts a number to a string using a specified number of significant figures.

        Keyword Arguments:
        number -- the value (required)
        digits -- the number of significant digits (optional, default 6)
        include_thousands_separators -- whether to include separators for thousands (optional, defaults to True)
        preserve_trailing_zeros -- whether to preserve trailing zeros when computing significant digits (optional, defaults to False)
        """
        return self.__build_result("FormatNumber", number, digits, include_thousands_separators, preserve_trailing_zeros)

    def fn(self, number: float, digits: int = 6, include_thousands_separators: bool = True, preserve_trailing_zeros: bool = False) -> str:
        """
        Converts a number to a string using a specified number of significant figures.

        Keyword Arguments:
        number -- the value (required)
        digits -- the number of significant digits (optional, default 6)
        include_thousands_separators -- whether to include separators for thousands (optional, defaults to True)
        preserve_trailing_zeros -- whether to preserve trailing zeros when computing significant digits (optional, defaults to False)
        """
        return self.__build_result("FormatNumber", number, digits, include_thousands_separators, preserve_trailing_zeros)

    def format_number_adaptive(self, number: float, adapt_size: float, digits: int = 6, include_thousands_separators: bool = True, preserve_trailing_zeros: bool = False) -> str:
        """
        Converts a number to a string using a specified number of significant figures, adapted to the precision of a second number.

        Keyword Arguments:
        number -- the value (required)
        adapt_size -- the second value, to adapt precision to (required)
        digits -- the number of significant digits (optional, default 6)
        include_thousands_separators -- whether to include separators for thousands (optional, defaults to True)
        preserve_trailing_zeros -- whether to preserve trailing zeros when computing significant digits (optional, defaults to False)
        """
        return self.__build_result("FormatNumberAdaptive", number, adapt_size, digits, include_thousands_separators, preserve_trailing_zeros)

    def fn_a(self, number: float, adapt_size: float, digits: int = 6, include_thousands_separators: bool = True, preserve_trailing_zeros: bool = False) -> str:
        """
        Converts a number to a string using a specified number of significant figures, adapted to the precision of a second number.

        Keyword Arguments:
        number -- the value (required)
        adapt_size -- the second value, to adapt precision to (required)
        digits -- the number of significant digits (optional, default 6)
        include_thousands_separators -- whether to include separators for thousands (optional, defaults to True)
        preserve_trailing_zeros -- whether to preserve trailing zeros when computing significant digits (optional, defaults to False)
        """
        return self.__build_result("FormatNumberAdaptive", number, adapt_size, digits, include_thousands_separators, preserve_trailing_zeros)


@contextmanager
def start_new(auto_shutdown: bool = True, timeout: int = 300, auto_wait_for_ready: bool = True, start_minimized: bool = False) -> Iterator[EvsProcess]:
    """
    Start a new instance of EVS, and connect to it.

    Note that this is intended to be used with the "with evs_automation.start_new() as evs:" syntax

    Keyword Arguments:
    auto_shutdown -- Whether to shut down after the scope used in "with" syntax ends (optional, defaults to True)
    timeout -- number of seconds to wait for EVS to startup and get licensing (optional, defaults to 300)
    auto_wait_for_ready -- whether to automatically wait until EVS is ready before continuing (optional, defaults to True)
    start_minimized -- whether to start EVS in a minimized state (optional, defaults to False)
    """
    exe = _find_evs_executable_path()
    args = [exe, '-n', '-w', '-m'] if start_minimized else [exe, '-n', '-w']
    process = subprocess.Popen(args)
    _pid = process.pid
    time.sleep(1.0)
    proc = EvsProcess(_pid, timeout)
    try:
        version = proc.get_api_version()
        if (version != 1.0):
            raise ValueError("EVS does not support proper API version for this release.")
        if auto_wait_for_ready:
            proc.wait_for_ready()
        yield proc
    except:
        proc.close()
        raise
    else:
        if auto_shutdown:
            proc.shutdown()
        proc.close()

@contextmanager
def connect_to_existing(pid: int = -1, auto_shutdown: bool = False, timeout: int = 60, auto_wait_for_ready: bool = True) -> Iterator[EvsProcess]:
    """
    Connect to an existing, running instance of EVS.

    Note that this is intended to be used with the "with evs_automation.connect_to_existing() as evs:" syntax

    Keyword Arguments:
    pid -- The process ID of the EVS instance to connect to. If -1, try to find a running instance (optional, defaults to -1)
    auto_shutdown -- Whether to shut down after the scope used in "with" syntax ends (optional, defaults to False)
    timeout -- number of seconds to wait for EVS to startup and get licensing (optional, defaults to 60)
    auto_wait_for_ready -- whether to automatically wait until EVS is ready before continuing (optional, defaults to True)
    """
    _pid = _set_or_find_pid(pid)

    proc = EvsProcess(_pid, timeout)
    try:
        version = proc.get_api_version()
        if (version != 1.0):
            raise ValueError("EVS does not support proper API version for this release.")
        if auto_wait_for_ready:
            proc.wait_for_ready()
        yield proc
    except:
        proc.close()
        raise
    else:
        if auto_shutdown:
            proc.shutdown()
        proc.close()
