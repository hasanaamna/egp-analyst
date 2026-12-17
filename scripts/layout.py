"""Column layout of the original EGP datalogs (one CSV per raw log file), shared by the run preparation scripts.

Header of every datalog:
  SerialNo, ROLL, PITCH, YAW, ODDO1, ODDO1_SPEED, ODDO2, ODDO2_SPEED, VELOCITY, BATTERY_PERCENTAGE, BATTERY_VOLTAGE,
  TEMP1, TEMP2, Filename, F1H1..F1H4, F1P1, F2H1..F2H4, F2P2, ... F12H1..F12H4, F12P4,
  M1H1..M1H4, M1P1, ... M4H1..M4H4, M4P4, ScaledM1H1, Oddometer_count_1, ... ScaledM4H1, Oddometer_count_4, ODDO4, ODDO3

  FnHk     Hall channel k of flapper n; sensor number (n-1)*4 + k, so sensor 17 = F5H1. FnPk columns are not used.
  MnHk     odometer wheel MCU n, channel k (MnH1 is the wheel signal the odometer scan counts).
  SerialNo row counter inside the file; restarts at 0 in every file.
  Filename raw file number.
The row number in the whole run (the old GLOBAL_ROW) is the file's first row plus SerialNo: see file_row0().
"""
import os, re, json

# Folder with the datalogs: set EGP_DATA (no built-in run path). File names DataLogs-<n>.csv; change PATTERN if needed.
DATA = os.environ.get('EGP_DATA', '')
PATTERN = 'DataLogs-{fno}.csv'

SERIAL, FILENO = 'SerialNo', 'Filename'
ROLL, PITCH, YAW = 'ROLL', 'PITCH', 'YAW'


def chname(k, hpf=4):
    """Hall column of sensor number k (1-based): 1 -> F1H1, 17 -> F5H1, 48 -> F12H4."""
    return f'F{(k - 1) // hpf + 1}H{(k - 1) % hpf + 1}'


def odo_col(wheel, ch=1):
    """Odometer wheel MCU column: odo_col(2) -> M2H1."""
    return f'M{wheel}H{ch}'


def _data():
    if not DATA or not os.path.isdir(DATA):
        raise SystemExit('Set EGP_DATA to the folder with the datalog CSV files (for example: set EGP_DATA=D:\\run\\DATALOGS).')
    return DATA


def datalog(fno):
    return os.path.join(_data(), PATTERN.format(fno=fno))


def file_numbers():
    """Datalog file numbers found in the data folder, in order."""
    pat = re.compile('^' + re.escape(PATTERN).replace(re.escape('{fno}'), r'(\d+)') + '$', re.I)
    return sorted(int(m.group(1)) for f in os.listdir(_data()) if (m := pat.match(f)))


_ROW0 = None


def file_row0(fno):
    """First row of file fno in the whole run: the rows of the earlier files in the data folder (SerialNo restarts at 0
    in every file). Rows are counted once and cached in file_rows.json in the data folder."""
    global _ROW0
    if _ROW0 is None:
        cache = os.path.join(_data(), 'file_rows.json')
        rows = json.load(open(cache)) if os.path.exists(cache) else {}
        nums = file_numbers()
        for f in nums:
            if str(f) not in rows:
                with open(datalog(f), 'rb') as fh: rows[str(f)] = sum(1 for _ in fh) - 1
        json.dump(rows, open(cache, 'w'))
        _ROW0, acc = {}, 0
        for f in nums: _ROW0[f] = acc; acc += rows[str(f)]
    return _ROW0[fno]
