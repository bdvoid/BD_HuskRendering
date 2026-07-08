#!/usr/bin/env python3

import json
import os
import queue
import shlex
import shutil
import subprocess
import threading
import re
import time
from dataclasses import dataclass, fields
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

APP_DIR = Path(__file__).resolve().parent
LAST_USED_CONFIG_PATH = APP_DIR / 'last_used_config.json'
PREFERRED_HUSK_PATH = Path(r'C:\Program Files\Side Effects Software\Houdini 21.0.729\bin\husk.exe')
RENDERER = 'BRAY_HdKarmaXPU'
FRAME_TIMEOUT_SECONDS = 3600
PROGRESS_PATTERN = re.compile(r'ALF_PROGRESS\s+(\d+)%')
STATUS_READY = 'Ready'
STATUS_RENDERING = 'Rendering'
STATUS_COMPLETED = 'Completed'
STATUS_FAILED = 'Failed'
STATUS_CANCELLED = 'Cancelled'

DEFAULT_CONFIG = {
    'path': '',
    'frame_start': 1,
    'frame_end': 1800,
    'purpose': 'geometry,render',
    'complexity': 'veryhigh',
    'resscale': '',
    'pixelsamples': 256,
    'opath': '',
    'snapshot': 300,
    'verbose_level': '1aet',
    'extra_args': '',
    'disable_embree': False,
}


@dataclass
class RenderConfig:
    path: str = DEFAULT_CONFIG['path']
    frame_start: int = DEFAULT_CONFIG['frame_start']
    frame_end: int = DEFAULT_CONFIG['frame_end']
    purpose: str = DEFAULT_CONFIG['purpose']
    complexity: str = DEFAULT_CONFIG['complexity']
    resscale: str = DEFAULT_CONFIG['resscale']
    pixelsamples: int = DEFAULT_CONFIG['pixelsamples']
    opath: str = DEFAULT_CONFIG['opath']
    snapshot: int = DEFAULT_CONFIG['snapshot']
    verbose_level: str = DEFAULT_CONFIG['verbose_level']
    extra_args: str = DEFAULT_CONFIG['extra_args']
    disable_embree: bool = DEFAULT_CONFIG['disable_embree']

    @classmethod
    def from_mapping(cls, data):
        merged = DEFAULT_CONFIG.copy()
        if data:
            merged.update(data)
        values = {field.name: merged.get(field.name, getattr(cls, field.name, None)) for field in fields(cls)}
        return cls(**values)

    def to_dict(self):
        return {field.name: getattr(self, field.name) for field in fields(self)}


class ConfigStore:
    @staticmethod
    def load_last_used():
        if not LAST_USED_CONFIG_PATH.exists():
            return RenderConfig()
        try:
            with LAST_USED_CONFIG_PATH.open('r', encoding='utf-8') as handle:
                data = json.load(handle)
            return RenderConfig.from_mapping(data)
        except Exception:
            return RenderConfig()

    @staticmethod
    def save_last_used(config):
        with LAST_USED_CONFIG_PATH.open('w', encoding='utf-8') as handle:
            json.dump(config.to_dict(), handle, indent=2)

    @staticmethod
    def save_cfg(path, config):
        with open(path, 'w', encoding='utf-8') as handle:
            for key, value in config.to_dict().items():
                handle.write(f'{key}={value}\n')

    @staticmethod
    def load_cfg(path):
        loaded = {}
        with open(path, 'r', encoding='utf-8') as handle:
            for raw_line in handle:
                line = raw_line.strip()
                if not line or '=' not in line:
                    continue
                key, value = line.split('=', 1)
                if key in {'frame_start', 'frame_end', 'pixelsamples', 'snapshot'}:
                    loaded[key] = int(value)
                elif key == 'disable_embree':
                    loaded[key] = value.lower() in {'1', 'true', 'yes'}
                else:
                    loaded[key] = value
        return RenderConfig.from_mapping(loaded)


def split_extra_args(extra_args):
    if not extra_args.strip():
        return []
    if os.name == 'nt':
        return shlex.split(extra_args, posix=False)
    return shlex.split(extra_args)


def resolve_husk_executable():
    if PREFERRED_HUSK_PATH.exists():
        return str(PREFERRED_HUSK_PATH)
    return shutil.which('husk')


def parse_progress_line(line):
    match = PROGRESS_PATTERN.search(line)
    if not match:
        return None
    return max(0, min(100, int(match.group(1))))


def build_husk_command(husk_executable, config, frame):
    command = [
        husk_executable,
        config.path,
        '--frame',
        str(frame),
        '-R',
        RENDERER,
        '--purpose',
        config.purpose,
        '--complexity',
        config.complexity,
        '--snapshot',
        str(config.snapshot),
        '--verbose',
        config.verbose_level,
    ]

    if config.pixelsamples > 0:
        command.extend(['--pixel-samples', str(config.pixelsamples)])

    if config.resscale.strip():
        width, height = config.resscale.split()
        command.extend(['--res', width, height])

    if config.opath.strip():
        command.extend(['--output', config.opath])

    command.extend(split_extra_args(config.extra_args))
    return command


class RenderWorker(threading.Thread):
    def __init__(self, config, husk_executable, event_queue):
        super().__init__(daemon=True)
        self.config = config
        self.husk_executable = husk_executable
        self.event_queue = event_queue
        self.stop_requested = threading.Event()

    def emit(self, event_type, **payload):
        self.event_queue.put({'type': event_type, **payload})

    def request_stop(self):
        self.stop_requested.set()

    def run(self):
        total_frames = (self.config.frame_end - self.config.frame_start) + 1
        failed_frames = []
        start_time = time.time()
        self.emit(
            'started',
            total_frames=total_frames,
            timestamp=datetime.now().strftime('%H:%M:%S'),
            husk_executable=self.husk_executable,
        )

        for completed_before, frame in enumerate(range(self.config.frame_start, self.config.frame_end + 1)):
            if self.stop_requested.is_set():
                self.emit(
                    'finished',
                    status=STATUS_CANCELLED,
                    failed_frames=failed_frames,
                    elapsed=time.time() - start_time,
                    total_frames=total_frames,
                    completed_frames=completed_before,
                )
                return

            command = build_husk_command(self.husk_executable, self.config, frame)
            self.emit('frame_started', frame=frame, completed_frames=completed_before, total_frames=total_frames, command=command)
            frame_started_at = time.time()

            try:
                process = subprocess.Popen(
                    command,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding='utf-8',
                    errors='replace',
                    bufsize=1,
                    env=self._build_environment(),
                )
                output_lines = []
                timed_out = False
                last_progress = 0

                while True:
                    if self.stop_requested.is_set() and process.poll() is None:
                        process.terminate()

                    if time.time() - frame_started_at > FRAME_TIMEOUT_SECONDS and process.poll() is None:
                        timed_out = True
                        process.terminate()

                    line = process.stdout.readline() if process.stdout else ''
                    if line:
                        clean_line = line.rstrip()
                        output_lines.append(clean_line)
                        self.emit(
                            'log_line',
                            frame=frame,
                            line=clean_line,
                            elapsed=time.time() - start_time,
                            completed_frames=completed_before,
                            total_frames=total_frames,
                            frame_progress=last_progress,
                        )
                        progress_value = parse_progress_line(clean_line)
                        if progress_value is not None:
                            last_progress = progress_value
                            self.emit(
                                'frame_progress',
                                frame=frame,
                                progress_value=progress_value,
                                elapsed=time.time() - start_time,
                                completed_frames=completed_before,
                                total_frames=total_frames,
                            )
                        continue

                    if process.poll() is not None:
                        break

                    time.sleep(0.05)

                return_code = process.wait()
                duration = time.time() - frame_started_at
                success = (return_code == 0) and not timed_out and not self.stop_requested.is_set()
                output = '\n'.join(line for line in output_lines if line.strip())
                if not success:
                    failed_frames.append(frame)
                self.emit(
                    'frame_finished',
                    frame=frame,
                    success=success,
                    duration=duration,
                    completed_frames=completed_before + 1,
                    total_frames=total_frames,
                    elapsed=time.time() - start_time,
                    failed_frames=list(failed_frames),
                    output=output,
                    timed_out=timed_out,
                    cancelled=self.stop_requested.is_set(),
                )
            except Exception as exc:
                duration = time.time() - frame_started_at
                failed_frames.append(frame)
                self.emit(
                    'frame_finished',
                    frame=frame,
                    success=False,
                    duration=duration,
                    completed_frames=completed_before + 1,
                    total_frames=total_frames,
                    elapsed=time.time() - start_time,
                    failed_frames=list(failed_frames),
                    output=str(exc),
                )

        final_status = STATUS_COMPLETED if not failed_frames else STATUS_FAILED
        self.emit(
            'finished',
            status=final_status,
            failed_frames=failed_frames,
            elapsed=time.time() - start_time,
            total_frames=total_frames,
            completed_frames=total_frames,
        )

    def _build_environment(self):
        env = os.environ.copy()
        if self.config.disable_embree:
            env['KARMA_XPU_DISABLE_EMBREE_DEVICE'] = '1'
        else:
            env.pop('KARMA_XPU_DISABLE_EMBREE_DEVICE', None)
        return env

class HuskRendererApp:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title('Husk USD Renderer')
        self.root.geometry('1120x760')
        self.root.minsize(980, 680)
        self.root.configure(bg='#111111')
        self.root.protocol('WM_DELETE_WINDOW', self.on_close)

        self.style = ttk.Style()
        try:
            self.style.theme_use('clam')
        except tk.TclError:
            pass
        self._configure_style()

        self.event_queue = queue.Queue()
        self.render_worker = None
        self.current_total_frames = 0

        self.status_var = tk.StringVar(value=STATUS_READY)
        self.progress_var = tk.DoubleVar(value=0.0)
        self.progress_text_var = tk.StringVar(value='0 / 0 frames')
        self.timing_var = tk.StringVar(value='Elapsed: 00:00:00 | ETA: --:--:--')
        self.summary_var = tk.StringVar(value='Select a USD file and review the render settings.')
        self.husk_path_var = tk.StringVar(value='Husk: checking...')

        self.path_var = tk.StringVar()
        self.frame_start_var = tk.StringVar()
        self.frame_end_var = tk.StringVar()
        self.purpose_var = tk.StringVar()
        self.complexity_var = tk.StringVar()
        self.resscale_var = tk.StringVar()
        self.pixelsamples_var = tk.StringVar()
        self.opath_var = tk.StringVar()
        self.snapshot_var = tk.StringVar()
        self.verbose_var = tk.StringVar()
        self.extra_args_var = tk.StringVar()
        self.disable_embree_var = tk.BooleanVar()

        self._build_layout()
        self.load_config_into_form(ConfigStore.load_last_used())
        self.refresh_husk_path_label()
        self.root.after(100, self.process_events)

    def _configure_style(self):
        self.style.configure('TFrame', background='#111111')
        self.style.configure('Card.TFrame', background='#171717')
        self.style.configure('Header.TLabel', background='#111111', foreground='#f1f1f1', font=('Segoe UI', 14, 'bold'))
        self.style.configure('Section.TLabel', background='#171717', foreground='#f1f1f1', font=('Segoe UI', 10, 'bold'))
        self.style.configure('Body.TLabel', background='#171717', foreground='#d8d8d8', font=('Segoe UI', 9))
        self.style.configure('StatusValue.TLabel', background='#171717', foreground='#7fd1ff', font=('Segoe UI', 16, 'bold'))
        self.style.configure('TLabel', background='#111111', foreground='#e2e2e2', font=('Segoe UI', 9))
        self.style.configure('TEntry', fieldbackground='#242424', foreground='#f0f0f0', insertcolor='#f0f0f0')
        self.style.configure('TCombobox', fieldbackground='#242424', foreground='#f0f0f0')
        self.style.configure('TCheckbutton', background='#171717', foreground='#e2e2e2')
        self.style.map('TCheckbutton', background=[('active', '#171717')])
        self.style.configure('TButton', background='#252525', foreground='#f0f0f0', padding=6)
        self.style.map('TButton', background=[('active', '#303030')])
        self.style.configure('Accent.TButton', background='#1f6feb', foreground='#ffffff', padding=6)
        self.style.map('Accent.TButton', background=[('active', '#3784ff')])
        self.style.configure('Danger.TButton', background='#933131', foreground='#ffffff', padding=6)
        self.style.map('Danger.TButton', background=[('active', '#b84040')])
        self.style.configure('Horizontal.TProgressbar', troughcolor='#222222', background='#1f6feb', bordercolor='#222222')

    def _build_layout(self):
        container = ttk.Frame(self.root, padding=16)
        container.pack(fill=tk.BOTH, expand=True)
        container.columnconfigure(0, weight=3)
        container.columnconfigure(1, weight=2)
        container.rowconfigure(1, weight=1)

        header_frame = ttk.Frame(container)
        header_frame.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(0, 12))
        header_frame.columnconfigure(1, weight=1)

        ttk.Label(header_frame, text='Husk USD Renderer', style='Header.TLabel').grid(row=0, column=0, sticky='w')
        ttk.Label(header_frame, textvariable=self.husk_path_var).grid(row=0, column=1, sticky='e')

        left_card = ttk.Frame(container, style='Card.TFrame', padding=16)
        left_card.grid(row=1, column=0, sticky='nsew', padx=(0, 10))
        left_card.columnconfigure(1, weight=1)

        right_card = ttk.Frame(container, style='Card.TFrame', padding=16)
        right_card.grid(row=1, column=1, sticky='nsew')
        right_card.columnconfigure(0, weight=1)
        right_card.rowconfigure(7, weight=1)

        self._build_form(left_card)
        self._build_status_panel(right_card)

    def _build_form(self, parent):
        ttk.Label(parent, text='Render Settings', style='Section.TLabel').grid(row=0, column=0, columnspan=3, sticky='w', pady=(0, 12))
        row = 1

        ttk.Label(parent, text='USD File Path').grid(row=row, column=0, sticky='w', pady=6)
        path_frame = ttk.Frame(parent, style='Card.TFrame')
        path_frame.grid(row=row, column=1, columnspan=2, sticky='ew')
        path_frame.columnconfigure(0, weight=1)
        self.path_entry = ttk.Entry(path_frame, textvariable=self.path_var)
        self.path_entry.grid(row=0, column=0, sticky='ew')
        self.path_browse_button = ttk.Button(path_frame, text='Browse...', command=self.browse_usd)
        self.path_browse_button.grid(row=0, column=1, padx=(8, 0))
        row += 1

        ttk.Label(parent, text='Frame Range').grid(row=row, column=0, sticky='w', pady=6)
        frame_frame = ttk.Frame(parent, style='Card.TFrame')
        frame_frame.grid(row=row, column=1, columnspan=2, sticky='w')
        self.frame_start_entry = ttk.Entry(frame_frame, textvariable=self.frame_start_var, width=10)
        self.frame_start_entry.grid(row=0, column=0, sticky='w')
        ttk.Label(frame_frame, text='to').grid(row=0, column=1, padx=6)
        self.frame_end_entry = ttk.Entry(frame_frame, textvariable=self.frame_end_var, width=10)
        self.frame_end_entry.grid(row=0, column=2, sticky='w')
        row += 1

        ttk.Label(parent, text='Purpose').grid(row=row, column=0, sticky='w', pady=6)
        self.purpose_entry = ttk.Entry(parent, textvariable=self.purpose_var)
        self.purpose_entry.grid(row=row, column=1, columnspan=2, sticky='ew')
        row += 1

        ttk.Label(parent, text='Complexity').grid(row=row, column=0, sticky='w', pady=6)
        self.complexity_combo = ttk.Combobox(parent, textvariable=self.complexity_var, values=['low', 'medium', 'high', 'veryhigh'], state='readonly')
        self.complexity_combo.grid(row=row, column=1, columnspan=2, sticky='ew')
        row += 1

        ttk.Label(parent, text='Resolution Override').grid(row=row, column=0, sticky='w', pady=6)
        self.resolution_entry = ttk.Entry(parent, textvariable=self.resscale_var)
        self.resolution_entry.grid(row=row, column=1, sticky='ew')
        ttk.Label(parent, text='Leave empty to use USD resolution').grid(row=row, column=2, sticky='w', padx=(8, 0))
        row += 1

        ttk.Label(parent, text='Pixel Samples').grid(row=row, column=0, sticky='w', pady=6)
        self.pixelsamples_entry = ttk.Entry(parent, textvariable=self.pixelsamples_var, width=12)
        self.pixelsamples_entry.grid(row=row, column=1, sticky='w')
        ttk.Label(parent, text='0 keeps the USD setting').grid(row=row, column=2, sticky='w', padx=(8, 0))
        row += 1

        ttk.Label(parent, text='Output Path').grid(row=row, column=0, sticky='w', pady=6)
        output_frame = ttk.Frame(parent, style='Card.TFrame')
        output_frame.grid(row=row, column=1, columnspan=2, sticky='ew')
        output_frame.columnconfigure(0, weight=1)
        self.output_entry = ttk.Entry(output_frame, textvariable=self.opath_var)
        self.output_entry.grid(row=0, column=0, sticky='ew')
        self.output_browse_button = ttk.Button(output_frame, text='Browse...', command=self.browse_output)
        self.output_browse_button.grid(row=0, column=1, padx=(8, 0))
        row += 1
        ttk.Label(parent, text='Use $F4 in the file name when writing sequences.').grid(row=row, column=1, columnspan=2, sticky='w')
        row += 1

        ttk.Label(parent, text='Snapshot Interval').grid(row=row, column=0, sticky='w', pady=6)
        self.snapshot_entry = ttk.Entry(parent, textvariable=self.snapshot_var, width=12)
        self.snapshot_entry.grid(row=row, column=1, sticky='w')
        row += 1

        ttk.Label(parent, text='Verbose Level').grid(row=row, column=0, sticky='w', pady=6)
        self.verbose_entry = ttk.Entry(parent, textvariable=self.verbose_var, width=12)
        self.verbose_entry.grid(row=row, column=1, sticky='w')
        ttk.Label(parent, text='Example: 1aet').grid(row=row, column=2, sticky='w', padx=(8, 0))
        row += 1

        ttk.Label(parent, text='Extra Husk Arguments').grid(row=row, column=0, sticky='w', pady=6)
        self.extra_args_entry = ttk.Entry(parent, textvariable=self.extra_args_var)
        self.extra_args_entry.grid(row=row, column=1, columnspan=2, sticky='ew')
        row += 1
        ttk.Label(parent, text='Example: --aa-samples 8 --cryptomatte').grid(row=row, column=1, columnspan=2, sticky='w')
        row += 1

        ttk.Label(parent, text='Embree CPU Device').grid(row=row, column=0, sticky='w', pady=6)
        self.embree_check = ttk.Checkbutton(parent, text='Disable and use GPU only', variable=self.disable_embree_var)
        self.embree_check.grid(row=row, column=1, columnspan=2, sticky='w')
        row += 1

        button_frame = ttk.Frame(parent, style='Card.TFrame')
        button_frame.grid(row=row, column=0, columnspan=3, sticky='ew', pady=(18, 0))
        for column in range(6):
            button_frame.columnconfigure(column, weight=1)

        self.start_button = ttk.Button(button_frame, text='Start Render', style='Accent.TButton', command=self.start_render)
        self.start_button.grid(row=0, column=0, padx=(0, 8), sticky='ew')
        self.cancel_button = ttk.Button(button_frame, text='Cancel Render', style='Danger.TButton', command=self.cancel_render, state=tk.DISABLED)
        self.cancel_button.grid(row=0, column=1, padx=(0, 8), sticky='ew')
        self.save_button = ttk.Button(button_frame, text='Save Config', command=self.save_config)
        self.save_button.grid(row=0, column=2, padx=(0, 8), sticky='ew')
        self.load_button = ttk.Button(button_frame, text='Load Config', command=self.load_config)
        self.load_button.grid(row=0, column=3, padx=(0, 8), sticky='ew')
        self.reset_button = ttk.Button(button_frame, text='Reset', command=self.reset_config)
        self.reset_button.grid(row=0, column=4, padx=(0, 8), sticky='ew')
        self.open_folder_button = ttk.Button(button_frame, text='Open Folder', command=self.open_app_folder)
        self.open_folder_button.grid(row=0, column=5, sticky='ew')

        self.form_inputs = [
            self.path_entry,
            self.path_browse_button,
            self.frame_start_entry,
            self.frame_end_entry,
            self.purpose_entry,
            self.complexity_combo,
            self.resolution_entry,
            self.pixelsamples_entry,
            self.output_entry,
            self.output_browse_button,
            self.snapshot_entry,
            self.verbose_entry,
            self.extra_args_entry,
            self.embree_check,
        ]

        parent.columnconfigure(1, weight=1)
        parent.columnconfigure(2, weight=1)

    def _build_status_panel(self, parent):
        ttk.Label(parent, text='Render Status', style='Section.TLabel').grid(row=0, column=0, sticky='w', pady=(0, 12))
        ttk.Label(parent, textvariable=self.status_var, style='StatusValue.TLabel').grid(row=1, column=0, sticky='w')
        ttk.Progressbar(parent, variable=self.progress_var, maximum=100).grid(row=2, column=0, sticky='ew', pady=(12, 6))
        ttk.Label(parent, textvariable=self.progress_text_var).grid(row=3, column=0, sticky='w')
        ttk.Label(parent, textvariable=self.timing_var).grid(row=4, column=0, sticky='w', pady=(4, 12))
        ttk.Label(parent, textvariable=self.summary_var, wraplength=360, justify=tk.LEFT, style='Body.TLabel').grid(row=5, column=0, sticky='nw')

        ttk.Label(parent, text='Live Log', style='Section.TLabel').grid(row=6, column=0, sticky='w', pady=(18, 8))
        log_frame = ttk.Frame(parent, style='Card.TFrame')
        log_frame.grid(row=7, column=0, sticky='nsew')
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)

        self.log_text = tk.Text(log_frame, wrap='word', height=20, bg='#0f0f0f', fg='#e7e7e7', insertbackground='#e7e7e7', relief='flat', padx=10, pady=10)
        self.log_text.grid(row=0, column=0, sticky='nsew')
        self.log_text.configure(state=tk.DISABLED)
        log_scrollbar = ttk.Scrollbar(log_frame, orient='vertical', command=self.log_text.yview)
        log_scrollbar.grid(row=0, column=1, sticky='ns')
        self.log_text.configure(yscrollcommand=log_scrollbar.set)

    def load_config_into_form(self, config):
        self.path_var.set(config.path)
        self.frame_start_var.set(str(config.frame_start))
        self.frame_end_var.set(str(config.frame_end))
        self.purpose_var.set(config.purpose)
        self.complexity_var.set(config.complexity)
        self.resscale_var.set(config.resscale)
        self.pixelsamples_var.set(str(config.pixelsamples))
        self.opath_var.set(config.opath)
        self.snapshot_var.set(str(config.snapshot))
        self.verbose_var.set(config.verbose_level)
        self.extra_args_var.set(config.extra_args)
        self.disable_embree_var.set(bool(config.disable_embree))

    def collect_config_from_form(self):
        try:
            config = RenderConfig(
                path=self.path_var.get().strip(),
                frame_start=int(self.frame_start_var.get().strip()),
                frame_end=int(self.frame_end_var.get().strip()),
                purpose=self.purpose_var.get().strip(),
                complexity=self.complexity_var.get().strip(),
                resscale=self.resscale_var.get().strip(),
                pixelsamples=int(self.pixelsamples_var.get().strip()),
                opath=self.opath_var.get().strip(),
                snapshot=int(self.snapshot_var.get().strip()),
                verbose_level=self.verbose_var.get().strip(),
                extra_args=self.extra_args_var.get().strip(),
                disable_embree=bool(self.disable_embree_var.get()),
            )
        except ValueError as exc:
            raise ValueError('Frame range, samples, and snapshot values must be valid integers.') from exc
        return config

    def validate_config(self, config):
        husk_executable = resolve_husk_executable()
        if not husk_executable:
            raise ValueError('husk.exe was not found on PATH. Start Houdini shell first or update your PATH.')
        if not config.path:
            raise ValueError('Please select a USD file.')
        if not os.path.isfile(config.path):
            raise ValueError(f'USD file not found:\n{config.path}')
        if config.frame_start > config.frame_end:
            raise ValueError('Start frame must be less than or equal to end frame.')
        if config.frame_start < 0 or config.frame_end < 0:
            raise ValueError('Frame values must be zero or greater.')
        if not config.purpose:
            raise ValueError('Purpose cannot be empty.')
        if not config.complexity:
            raise ValueError('Complexity cannot be empty.')
        if config.pixelsamples < 0:
            raise ValueError('Pixel samples must be zero or greater.')
        if config.snapshot < 0:
            raise ValueError('Snapshot interval must be zero or greater.')
        if config.resscale:
            parts = config.resscale.split()
            if len(parts) != 2 or not all(part.isdigit() for part in parts):
                raise ValueError('Resolution override must be two integers separated by a space, for example: 1920 1080')
        if config.opath:
            output_dir = Path(os.path.expandvars(config.opath)).expanduser().parent
            if str(output_dir) in {'', '.'}:
                output_dir = APP_DIR
            if not output_dir.exists():
                raise ValueError(f'Output directory does not exist:\n{output_dir}')
        try:
            split_extra_args(config.extra_args)
        except ValueError as exc:
            raise ValueError(f'Extra husk arguments could not be parsed:\n{exc}') from exc
        return husk_executable

    def start_render(self):
        if self.render_worker and self.render_worker.is_alive():
            return
        try:
            config = self.collect_config_from_form()
            husk_executable = self.validate_config(config)
            ConfigStore.save_last_used(config)
        except Exception as exc:
            messagebox.showerror('Cannot Start Render', str(exc))
            self.set_status(STATUS_FAILED)
            self.append_log(f'[ERROR] {exc}')
            return

        self.clear_log()
        self.current_total_frames = (config.frame_end - config.frame_start) + 1
        self.progress_var.set(0.0)
        self.progress_text_var.set(f'0 / {self.current_total_frames} frames')
        self.timing_var.set('Elapsed: 00:00:00 | ETA: --:--:--')
        self.summary_var.set(f'Rendering {Path(config.path).name} with {RENDERER}.')
        self.set_status(STATUS_RENDERING)
        self.set_render_controls(rendering=True)
        self.append_log(f'[INFO] Render queued at {datetime.now().strftime("%H:%M:%S")}')
        self.append_log(f'[INFO] Husk executable: {husk_executable}')

        self.render_worker = RenderWorker(config, husk_executable, self.event_queue)
        self.render_worker.start()

    def cancel_render(self):
        if self.render_worker and self.render_worker.is_alive():
            self.render_worker.request_stop()
            self.append_log('[INFO] Cancel requested. The current frame will finish or time out before stopping.')
            self.summary_var.set('Cancel requested. Waiting for the current frame to stop safely.')

    def save_config(self):
        try:
            config = self.collect_config_from_form()
        except Exception as exc:
            messagebox.showerror('Save Config', str(exc))
            return
        filename = filedialog.asksaveasfilename(
            title='Save Configuration',
            defaultextension='.cfg',
            filetypes=[('Config files', '*.cfg'), ('All files', '*.*')],
        )
        if not filename:
            return
        try:
            ConfigStore.save_cfg(filename, config)
            ConfigStore.save_last_used(config)
            self.append_log(f'[INFO] Config saved to {filename}')
        except Exception as exc:
            messagebox.showerror('Save Config', f'Failed to save configuration.\n{exc}')

    def load_config(self):
        filename = filedialog.askopenfilename(
            title='Load Configuration',
            filetypes=[('Config files', '*.cfg'), ('All files', '*.*')],
        )
        if not filename:
            return
        try:
            config = ConfigStore.load_cfg(filename)
            self.load_config_into_form(config)
            ConfigStore.save_last_used(config)
            self.append_log(f'[INFO] Config loaded from {filename}')
        except Exception as exc:
            messagebox.showerror('Load Config', f'Failed to load configuration.\n{exc}')

    def reset_config(self):
        config = RenderConfig()
        self.load_config_into_form(config)
        ConfigStore.save_last_used(config)
        self.append_log('[INFO] Settings reset to defaults.')
        self.set_status(STATUS_READY)
        self.summary_var.set('Settings were reset to the default values.')

    def browse_usd(self):
        filename = filedialog.askopenfilename(
            title='Select USD File',
            filetypes=[('USD files', '*.usd *.usda *.usdc'), ('All files', '*.*')],
        )
        if filename:
            self.path_var.set(filename)
            self.summary_var.set(f'Selected USD file: {Path(filename).name}')

    def browse_output(self):
        filename = filedialog.asksaveasfilename(
            title='Set Output File',
            filetypes=[('EXR files', '*.exr'), ('PNG files', '*.png'), ('All files', '*.*')],
            initialfile='render.$F4.exr',
        )
        if filename:
            self.opath_var.set(filename)

    def open_app_folder(self):
        os.startfile(APP_DIR)

    def refresh_husk_path_label(self):
        husk_executable = resolve_husk_executable()
        if husk_executable:
            self.husk_path_var.set(f'Husk: {husk_executable}')
        else:
            self.husk_path_var.set('Husk: not found on PATH')

    def set_render_controls(self, rendering):
        general_state = tk.DISABLED if rendering else tk.NORMAL
        self.start_button.configure(state=tk.DISABLED if rendering else tk.NORMAL)
        self.cancel_button.configure(state=tk.NORMAL if rendering else tk.DISABLED)
        self.save_button.configure(state=general_state)
        self.load_button.configure(state=general_state)
        self.reset_button.configure(state=general_state)
        self.open_folder_button.configure(state=general_state)

        for widget in self.form_inputs:
            if widget is self.complexity_combo:
                widget.configure(state='disabled' if rendering else 'readonly')
            else:
                widget.configure(state='disabled' if rendering else 'normal')

    def process_events(self):
        while True:
            try:
                event = self.event_queue.get_nowait()
            except queue.Empty:
                break
            self.handle_render_event(event)
        self.root.after(100, self.process_events)

    def handle_render_event(self, event):
        event_type = event['type']
        if event_type == 'started':
            self.append_log(f"[INFO] Render started at {event['timestamp']}")
            self.summary_var.set(f"Rendering {self.current_total_frames} frame(s) with {RENDERER}.")
        elif event_type == 'frame_started':
            command_preview = subprocess.list2cmdline(event['command'])
            self.append_log(f"[FRAME {event['frame']:04d}] Started")
            self.append_log(f'[CMD] {command_preview}')
            self._update_progress(event['completed_frames'], event['total_frames'], None)
        elif event_type == 'log_line':
            self.append_log(event['line'])
            eta_seconds = self.compute_eta(event['elapsed'], event['completed_frames'], event['total_frames'], event.get('frame_progress', 0))
            self._update_progress(
                event['completed_frames'],
                event['total_frames'],
                eta_seconds,
                event['elapsed'],
                current_frame_progress=event.get('frame_progress', 0),
            )
        elif event_type == 'frame_progress':
            self.summary_var.set(f"Rendering frame {event['frame']:04d}: {event['progress_value']}%")
            eta_seconds = self.compute_eta(event['elapsed'], event['completed_frames'], event['total_frames'], event['progress_value'])
            self._update_progress(
                event['completed_frames'],
                event['total_frames'],
                eta_seconds,
                event['elapsed'],
                current_frame_progress=event['progress_value'],
            )
        elif event_type == 'frame_finished':
            status_text = 'OK' if event['success'] else 'FAILED'
            duration_text = self.format_seconds(event['duration'], include_hours=False)
            self.append_log(f"[FRAME {event['frame']:04d}] {status_text} in {duration_text}")
            if event.get('timed_out'):
                self.append_log(f"[WARN] Frame {event['frame']:04d} timed out after {FRAME_TIMEOUT_SECONDS} seconds.")
            if event.get('cancelled'):
                self.append_log(f"[INFO] Frame {event['frame']:04d} stopped after a cancel request.")
            eta_seconds = self.compute_eta(event['elapsed'], event['completed_frames'], event['total_frames'])
            self._update_progress(event['completed_frames'], event['total_frames'], eta_seconds, event['elapsed'])
            if event['failed_frames']:
                self.summary_var.set(f"Failed frames so far: {', '.join(str(frame) for frame in event['failed_frames'])}")
        elif event_type == 'finished':
            self.set_status(event['status'])
            self.set_render_controls(rendering=False)
            elapsed_text = self.format_seconds(event['elapsed'])
            if event['status'] == STATUS_COMPLETED:
                self.summary_var.set(f'Render completed successfully in {elapsed_text}.')
                self.append_log(f'[DONE] Render completed in {elapsed_text}.')
            elif event['status'] == STATUS_CANCELLED:
                self.summary_var.set(f'Render cancelled after {elapsed_text}.')
                self.append_log(f'[INFO] Render cancelled after {elapsed_text}.')
            else:
                failed_summary = ', '.join(str(frame) for frame in event['failed_frames']) or 'unknown'
                self.summary_var.set(f'Render finished with failed frames: {failed_summary}')
                self.append_log(f'[WARN] Render finished with failed frames: {failed_summary}')
            self._update_progress(event['completed_frames'], event['total_frames'], 0, event['elapsed'])
            self.render_worker = None
            self.refresh_husk_path_label()

    def _update_progress(self, completed_frames, total_frames, eta_seconds, elapsed_seconds=None, current_frame_progress=0):
        frame_fraction = max(0.0, min(1.0, current_frame_progress / 100.0))
        overall_completed = completed_frames + frame_fraction
        percent = (overall_completed / total_frames) * 100 if total_frames else 0
        self.progress_var.set(percent)
        if current_frame_progress and completed_frames < total_frames:
            active_frame = completed_frames + 1
            self.progress_text_var.set(f'{completed_frames} / {total_frames} frames | frame {active_frame}: {current_frame_progress}%')
        else:
            self.progress_text_var.set(f'{completed_frames} / {total_frames} frames')
        elapsed_label = self.format_seconds(elapsed_seconds or 0)
        eta_label = self.format_seconds(eta_seconds) if eta_seconds is not None else '--:--:--'
        self.timing_var.set(f'Elapsed: {elapsed_label} | ETA: {eta_label}')

    def set_status(self, status):
        self.status_var.set(status)

    def append_log(self, message):
        timestamp = datetime.now().strftime('%H:%M:%S')
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.insert(tk.END, f'[{timestamp}] {message}\n')
        self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)

    def clear_log(self):
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.delete('1.0', tk.END)
        self.log_text.configure(state=tk.DISABLED)

    def on_close(self):
        if self.render_worker and self.render_worker.is_alive():
            should_close = messagebox.askyesno(
                'Render In Progress',
                'A render is still running. Close the tool and cancel after the current frame finishes?',
            )
            if not should_close:
                return
            self.render_worker.request_stop()
        try:
            ConfigStore.save_last_used(self.collect_config_from_form())
        except Exception:
            pass
        self.root.destroy()

    @staticmethod
    def compute_eta(elapsed_seconds, completed_frames, total_frames, current_frame_progress=0):
        progress_units = completed_frames + max(0.0, min(1.0, current_frame_progress / 100.0))
        if progress_units <= 0 or progress_units >= total_frames:
            return 0
        average = elapsed_seconds / progress_units
        remaining_frames = total_frames - progress_units
        return int(average * remaining_frames)

    @staticmethod
    def format_seconds(seconds, include_hours=True):
        if seconds is None:
            return '--:--:--'
        seconds = max(0, int(seconds))
        hours, remainder = divmod(seconds, 3600)
        minutes, secs = divmod(remainder, 60)
        if include_hours:
            return f'{hours:02d}:{minutes:02d}:{secs:02d}'
        total_minutes = hours * 60 + minutes
        return f'{total_minutes:02d}:{secs:02d}'

    def run(self):
        self.root.mainloop()


def main():
    app = HuskRendererApp()
    app.run()


if __name__ == '__main__':
    main()
