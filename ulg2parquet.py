#!/usr/bin/env python3
"""
ulg2parquet.py — Converte un file ULG PX4 in Parquet compresso.

Estrae SOLO la fase FW e SOLO i topic per analisi di stabilita/FRF/TECS.

Uso:
    python ulg2parquet.py volo.ulg
    python ulg2parquet.py *.ulg -o ./parquet/

Caricamento dal tool:
    from ulg2parquet import load_parquet
    topics, params, fw_windows = load_parquet('log_68_fw.parquet')
    thr = topics['tecs_status']['throttle_sp'].values
"""

import sys, os, argparse, glob, json
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from pyulog import ULog

# ─── Set minimo topic: nome → (max_hz, campi, multi_id) ──────────────────────
TOPICS = {
    'vehicle_angular_velocity': (50, ['xyz[0]','xyz[1]','xyz[2]'], 0),
    'vehicle_rates_setpoint':   (50, ['roll','pitch','yaw'], 0),
    'actuator_controls_1':      (50, ['control[0]','control[1]','control[2]','control[3]'], 0),
    'vehicle_attitude':         (20, ['q[0]','q[1]','q[2]','q[3]'], 0),
    'vehicle_attitude_setpoint':(20, ['roll_body','pitch_body','yaw_body'], 0),
    'tecs_status':              (10, ['altitude_sp','altitude_filtered',
                                      'height_rate','height_rate_setpoint',
                                      'pitch_sp_rad','pitch_integ',
                                      'throttle_sp','throttle_integ',
                                      'total_energy','total_energy_sp',
                                      'total_energy_error','energy_distribution_error',
                                      'true_airspeed_filtered','true_airspeed_sp'], 0),
    'vehicle_local_position':   (10, ['x','y','z','vx','vy','vz','heading'], 0),
    'airspeed':                 (5,  ['indicated_airspeed_m_s','true_airspeed_m_s','confidence'], 0),
    'airspeed_validated':       (5,  ['indicated_airspeed_m_s','true_airspeed_m_s',
                                      'true_ground_minus_wind_m_s'], 0),
    'airspeed_wind':            (2,  ['tas_scale_raw','tas_scale_validated'], 0),
    'battery_status':           (2,  ['voltage_v','current_a','remaining','discharged_mah','warning'], 0),
    'vehicle_status':           (2,  ['nav_state','arming_state','failsafe','is_vtol'], 0),
    'vtol_vehicle_status':      (2,  ['vtol_in_rw_mode','vtol_in_trans_mode','vtol_transition_failsafe'], 0),
    'actuator_outputs':         (5,  ['output[0]','output[1]','output[2]','output[3]',
                                      'output[4]','output[5]','output[6]','output[7]'], 0),
    'wind':                     (1,  ['windspeed_north','windspeed_east','beta_innov'], 0),
    'sensor_gps':               (1,  ['fix_type','satellites_used','eph',
                                      'jamming_state','jamming_indicator','noise_per_ms'], 0),
    'vehicle_imu_status':       (1,  ['accel_vibration_metric','gyro_vibration_metric',
                                      'temperature_accel'], 0),
    'estimator_status':         (1,  ['filter_fault_flags','innovation_check_flags',
                                      'pos_horiz_accuracy'], 0),
    'rate_ctrl_status':         (5,  ['rollspeed_integ','pitchspeed_integ','yawspeed_integ'], 0),
    'sensor_gyro_fft':          (2,  ['peak_frequencies_x[0]','peak_frequencies_y[0]',
                                      'peak_snr_x[0]','peak_snr_y[0]'], 0),
}


def find_fw_windows(log, margin_s=8.0, min_dur_s=30.0):
    vtol = next((d for d in log.data_list
                 if d.name == 'vtol_vehicle_status' and d.multi_id == 0), None)
    if vtol is None:
        return []

    vt = vtol.data['timestamp'] / 1e6
    rw = vtol.data['vtol_in_rw_mode']
    tr = vtol.data['vtol_in_trans_mode']
    fw = (rw == 0) & (tr == 0)

    vs = next((d for d in log.data_list
               if d.name == 'vehicle_status' and d.multi_id == 0), None)
    if vs is not None:
        arm_t  = vs.data['timestamp'] / 1e6
        arm_st = vs.data['arming_state']
        armed  = np.interp(vt, arm_t, arm_st.astype(float)) > 1.5
        fw = fw & armed

    changes = np.diff(fw.astype(int))
    starts  = list(np.where(changes == 1)[0] + 1)
    ends    = list(np.where(changes == -1)[0] + 1)
    if fw[0]:  starts = [0] + starts
    if fw[-1]: ends   = ends + [len(fw)]

    windows = []
    for s, e in zip(starts, ends):
        t0 = vt[s] + margin_s
        t1 = vt[min(e, len(vt)-1)]
        if t1 - t0 >= min_dur_s:
            windows.append((float(t0), float(t1)))
    return windows


def extract_topic(log, name, mid, fields, fw_windows, max_hz):
    src = next((d for d in log.data_list
                if d.name == name and d.multi_id == mid), None)
    if src is None:
        return None

    t = src.data['timestamp'] / 1e6
    # maschera FW
    mask = np.zeros(len(t), dtype=bool)
    for t0, t1 in fw_windows:
        mask |= (t >= t0) & (t <= t1)
    if mask.sum() == 0:
        return None

    t_sel = t[mask]
    # decimazione
    if max_hz and len(t_sel) > 1:
        rate = 1.0 / np.median(np.diff(t_sel))
        if rate > max_hz * 1.1:
            step = max(1, int(round(rate / max_hz)))
            idx  = np.arange(0, mask.sum(), step)
            t_sel = t_sel[idx]
            mask_idx = np.where(mask)[0][idx]
        else:
            mask_idx = np.where(mask)[0]
    else:
        mask_idx = np.where(mask)[0]

    avail = [f for f in (fields or []) if f in src.data] or \
            [k for k in src.data if k != 'timestamp']
    if not avail:
        return None

    return {'timestamp_s': t_sel,
            **{f: src.data[f][mask_idx] for f in avail}}


def convert(ulg_path, output_dir=None, verbose=True):
    def log(msg):
        if verbose: print(msg)

    output_dir = output_dir or os.path.dirname(ulg_path) or '.'
    os.makedirs(output_dir, exist_ok=True)
    base     = os.path.splitext(os.path.basename(ulg_path))[0]
    out_path = os.path.join(output_dir, f'{base}_fw.parquet')

    size_in = os.path.getsize(ulg_path) / 1024 / 1024
    log(f'  Caricamento {os.path.basename(ulg_path)} ({size_in:.1f} MB)...')
    ulog = ULog(ulg_path)

    params  = {k: str(v) for k, v in ulog.initial_parameters.items()}
    windows = find_fw_windows(ulog)

    if not windows:
        log('  ATTENZIONE: nessuna finestra FW trovata.')
        return None

    total_fw = sum(t1 - t0 for t0, t1 in windows)
    log(f'  Finestre FW: {len(windows)} ({total_fw/60:.1f} min)')
    for i, (t0, t1) in enumerate(windows):
        log(f'    [{i+1}] {t0:.1f}s → {t1:.1f}s  ({t1-t0:.0f}s)')

    # Estrai topic
    extracted = {}
    for tname, (hz, fields, mid) in TOPICS.items():
        data = extract_topic(ulog, tname, mid, fields, windows, hz)
        if data is not None:
            extracted[tname] = data
            n = len(data['timestamp_s'])
            log(f'    {tname:40s} {n:7d} pt  ~{n/total_fw:.1f} Hz')
        else:
            log(f'    {tname:40s} non trovato')

    # Anchor temporale = tecs_status (10 Hz, il più usato)
    anchor = next((n for n in ['tecs_status','vehicle_attitude','vehicle_angular_velocity']
                   if n in extracted), list(extracted.keys())[0])
    t_ref = extracted[anchor]['timestamp_s']

    # Costruisci tabella flat con interpolazione su t_ref
    cols    = {'t_s': pa.array(t_ref)}
    col_map = {}
    for tname, data in extracted.items():
        t_src = data['timestamp_s']
        for field, vals in data.items():
            if field == 'timestamp_s':
                continue
            col_key = f'{tname}__{field}'
            interp  = np.interp(t_ref, t_src, vals.astype(np.float64))
            cols[col_key]    = pa.array(interp)
            col_map[col_key] = tname

    schema = pa.schema(
        [(k, v.type) for k, v in cols.items()],
        metadata={
            b'params':     json.dumps(params).encode(),
            b'col_map':    json.dumps(col_map).encode(),
            b'fw_windows': json.dumps(windows).encode(),
            b'source':     os.path.basename(ulg_path).encode(),
            b'anchor':     anchor.encode(),
        }
    )

    pq.write_table(pa.table(cols, schema=schema), out_path,
                   compression='zstd', compression_level=9,
                   row_group_size=50000)

    size_out = os.path.getsize(out_path) / 1024 / 1024
    log(f'  → {out_path}')
    log(f'     {size_in:.1f} MB → {size_out:.1f} MB  '
        f'({size_in/size_out:.0f}×  risparmio {(1-size_out/size_in)*100:.0f}%)')
    return out_path


def load_parquet(path):
    """
    Carica un file _fw.parquet prodotto da questo script.

    Returns:
        topics     : dict nome_topic → pandas.DataFrame con timestamp_s + campi
        params     : dict parametri PX4 (stringhe)
        fw_windows : lista di (t0, t1) in secondi

    Esempio:
        topics, params, wins = load_parquet('log_68_fw.parquet')
        thr = topics['tecs_status']['throttle_sp'].values
        pit = topics['vehicle_attitude']['q[1]'].values
    """
    import pandas as pd

    tbl  = pq.read_table(path)
    meta = {k.decode(): v.decode() for k, v in tbl.schema.metadata.items()}

    params     = json.loads(meta.get('params',    '{}'))
    col_map    = json.loads(meta.get('col_map',   '{}'))
    fw_windows = json.loads(meta.get('fw_windows','[]'))

    df = tbl.to_pandas().rename(columns={'t_s': 'timestamp_s'})

    topics = {}
    for col_key, tname in col_map.items():
        field = col_key.split('__', 1)[1]
        if tname not in topics:
            topics[tname] = df[['timestamp_s']].copy()
        topics[tname][field] = df[col_key]

    return topics, params, fw_windows


if __name__ == '__main__':
    parser = argparse.ArgumentParser(
        description='Converte ULG PX4 in Parquet (solo fase FW, topic minimi)',
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('ulg_files', nargs='+')
    parser.add_argument('-o','--output', default=None, help='Cartella output')
    parser.add_argument('-q','--quiet',  action='store_true')
    args = parser.parse_args()

    files = []
    for p in args.ulg_files:
        files.extend(glob.glob(p) or [p])

    ok = 0
    for f in files:
        if not os.path.exists(f):
            print(f'File non trovato: {f}'); continue
        print(f'\n[{files.index(f)+1}/{len(files)}] {os.path.basename(f)}')
        try:
            if convert(f, args.output, verbose=not args.quiet):
                ok += 1
        except Exception as e:
            print(f'  ERRORE: {e}')
            import traceback; traceback.print_exc()

    print(f'\nConvertiti {ok}/{len(files)} file.')
