VDT EGP Analyst
===============

Start: double-click "Open EGP Analyst.bat". It starts the offline engine (egp_engine.py, this PC only,
address 127.0.0.1:8765) and opens the app in its own Edge or Chrome window. Close the minimised
"EGP Analyst engine" window to stop it. Nothing leaves the computer.
Needs Python 3.8 or newer with numpy and pandas; the .bat installs numpy and pandas the first time if missing.
The app starts empty. It has no demo data and no built-in run data: everything comes from the files you load.

Prepare data from the raw MCU files (tab "Prepare data", needs the engine)
  The three steps of the VDT Unpacker scripts, built in and run in ONE pass (backend\prepare.py, numpy and pandas only):
  clean, fill and merge (polars_full_processing_*.py), odometer count and interpolate (new_oddo_*.py), maximum odometer
  (oddo_max.py). Only <run>\Upload_Data1\new\DataLogs-N.csv is written: no Upload_Data or Upload_Data1 copies, no
  temporary files left. About 4 times faster and 4 times less disk than the three separate steps (whole-number columns
  are written as integers, counts to 8 decimals, ODDO and max_oddo to 0.1 micrometre).
  <run> holds DAC_MAIN_MCU, the flapper MCU folders and ODO_MCU, each with DataLogs-N.txt. Press Browse, pick the run
  folder, tick the ODDOs, Make datalogs. "Open the result in the analyzer" loads the newest output.
  Skip files already written continues an interrupted run. Also keep Upload_Data and Upload_Data1 writes the old
  intermediate sets as well. Command line: python backend\prepare.py <run folder> [--keep] [--skip-existing]
  (--steps 1,2,3 runs the old separate steps).
  "Rising edges per count": the unpacker scripts count every second rising edge (setting 2). The finished datalogs
  54 to 61 were made counting every edge, and the software reproduces them exactly with 1 (the default).
  The binary-to-text unpack step stays in the VDT Unpacker.

Load data (engine running)
  - Press "Open data folder" and pick the folder with the datalogs (DataLogs-<n>.csv). Pick From and To
    (default: every file). There is no limit on the number of files and every row is used at the full rate.
  - The first time a file is opened it is converted to a binary cache in ".egp_cache" next to the datalogs
    (about a quarter of the CSV size). Later opens of the same files take seconds. A changed CSV is converted again.
  - The Raw data chart reads the rows of the time window on screen from the cache, at full resolution
    (up to 600,000 rows per window; zoom in for every row of a longer stretch).
  - "Load calibration" reads a bench calibration CSV (S_NO, ID, Diameter, Depth, F1H1, ...). Without one the
    built-in 26 in bench table (tool EGP26-001) is used.
  - "Open tool CSV files" and drag and drop still read files inside the window, without the engine. With very
    many files the rows are then thinned to fit in memory; use "Open data folder" for full rate.
  - Without the engine (EGP_Analyst.html opened directly) the app works the same way as "Open tool CSV files".

Datalog layout (the only layout the app and scripts read)
  SerialNo, ROLL, PITCH, YAW, ODDO1, ODDO1_SPEED, ODDO2, ODDO2_SPEED, VELOCITY, BATTERY_PERCENTAGE, BATTERY_VOLTAGE,
  TEMP1, TEMP2, Filename, F1H1..F1H4, F1P1, ... F12H1..F12H4, F12P4, M1H1..M1H4, M1P1, ... M4H1..M4H4, M4P4,
  ScaledM1H1, Oddometer_count_1, ... ScaledM4H1, Oddometer_count_4, ODDO4, ODDO3
  - FnHk: Hall channel k on flapper n (sensor number (n-1)*4 + k, so F5H1 is sensor 17). FnPk: not used.
  - ODDO1 to ODDO4: odometer wheel distance in mm (Oddometer_count x 61.25), used for distance and speed.
  - MnHk: odometer wheel MCU n, shown only.
  - SerialNo restarts at 0 in every file; Filename is the raw file number. The row number in the run is
    counted over the files you load (the first loaded file starts at row 0).
  - A flapper MCU counts as missing on a row when one of its 16 Hall values is blank or all 16 are 0.
    Every row is kept; rows with a missing MCU keep blank sensors and a flag.
  - The sensor count comes from the file header, not from code.

Distance and speed
  From the ODDO wheels: each 0.1 s the wheel that moved furthest counts (steps of 0 to 60 mm per row only),
  speed over 1 s. Without usable wheel values distance is estimated from Hall activity and the assumed
  moving speed (Settings, default 0.5 m/s). Sample rate 1,500 rows/s is a working value (top bar).

Folders
  Open EGP Analyst.bat          start the engine and the app window (double-click)
  README.txt                    this guide
  backend\egp_engine.py         the offline engine (cache, whole-run build, row windows); serves frontend\
  backend\prepare.py            clean/fill/merge, odometer count and interpolate, max odometer
  frontend\                     the app
    EGP_Analyst.html            the built single-file app (what the engine serves)
    index.html, gen.js, real.js, engine_client.js
                                app source; rebuild after a change, from the frontend folder:
                                  node build.js . EGP_Analyst.html
  scripts\                      Python batch scripts for whole-run processing
    layout.py                   datalog column names used by the scripts
    scan2.py, odoscan.py, ovscan.py
                                per-file scans. Set EGP_DATA to the datalog folder first, e.g.
                                  set EGP_DATA=D:\run\DATALOGS
                                  python scripts\scan2.py scan2
                                Files are found as DataLogs-<n>.csv (PATTERN in layout.py).
                                scan2.py and ovscan.py also need load.py with CAL and LIVE
                                (one is in reports\egp-report\source).
    prep_run.py, ovbuild.py     whole-run distance map and overview from the scans and a pipebook:
                                  python scripts\prep_run.py pipebook.json <out dir> [run name] [rows per second]
                                  python scripts\ovbuild.py <out dir>\run_index.js <out dir>
  config\tool_profile_26in_48ch.json
                                26 in tool settings
  data\                         earlier run outputs: run_index_26in.js, run_overview_26in.js,
                                per_second_files_050_415.csv (not read by the app)
  reports\egp-report\           final report (HTML, PDF) and its build source
  old\egp-frontend\             the earlier app version, kept for reference
  backups\                      copies of files from before each change
