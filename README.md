# BD Husk Rendering

A Windows desktop utility for launching Houdini `husk` renders through a simple Tkinter UI.

This project is aimed at artists and TDs who want a lightweight render launcher for USD scenes without typing long command-line arguments every time. The tool wraps `husk.exe`, keeps the render window open during execution, shows live logs and progress, and stores the most recent render settings locally.

## Features

- Browse and launch `.usd`, `.usda`, and `.usdc` files from a desktop UI
- Configure frame range, purpose, complexity, resolution override, output path, pixel samples, snapshot interval, and verbose level
- Pass through extra `husk` arguments when needed
- Toggle Embree CPU device usage for GPU-only workflows
- Watch live render logs while the frame is running
- Parse `ALF_PROGRESS` output for real-time progress updates
- See elapsed time, ETA, overall status, and failed frames in the UI
- Save and load reusable `.cfg` presets
- Restore the last used settings automatically from `last_used_config.json`
- Launch with one click through Windows `.cmd` and `.vbs` helpers

## Project Files

- `BD_HuskRendering_Adv.py`: main desktop application
- `Launch_Husk_Renderer.cmd`: visible launcher that starts the Python app
- `Launch_Husk_Renderer.vbs`: quiet launcher for double-click use without a visible console window
- `last_used_config.json`: auto-saved local settings file
- `README.md`: project documentation

## Requirements

- Windows
- Python 3 with Tkinter available
- Houdini installed
- `husk.exe` available either through your environment `PATH` or at a known Houdini install path used by the script

## How It Works

The app collects render settings from the UI, builds the `husk` command, and runs the render in a background worker thread so the interface stays responsive. While rendering, the tool reads process output line by line, streams it into the live log panel, and updates progress information whenever `ALF_PROGRESS` messages appear.

## Launching The Tool

### Option 1: Double-click launch

Use one of these files in Windows Explorer:

- `Launch_Husk_Renderer.vbs` for a quiet desktop-style launch
- `Launch_Husk_Renderer.cmd` if you want to see console-side errors

### Option 2: Run with Python

```powershell
python BD_HuskRendering_Adv.py
```

## Typical Workflow

1. Launch the tool.
2. Select a USD file.
3. Set the frame range and render options.
4. Leave `Output Path` empty to use the USD-defined output, or set a custom output path.
5. Click `Start Render`.
6. Monitor the `Render Status` and `Live Log` panels.
7. Save a preset if you want to reuse the same setup later.

## Config Notes

- `Resolution Override` expects two integers separated by a space, for example `1920 1080`.
- `Pixel Samples` can be set to `0` to keep the USD setting.
- `Output Path` can include frame tokens such as `$F4`.
- `Extra Husk Arguments` are passed through to `husk` after argument parsing.
- Presets saved through `Save Config` use a simple `.cfg` format.
- The app also maintains a separate `last_used_config.json` for automatic restore on next launch.

## Husk Resolution Behavior

The script attempts to resolve `husk.exe` before launching a render. If the UI reports that Husk was not found, use one of these approaches:

- Launch the tool from an environment where Houdini paths are already configured
- Add the Houdini `bin` directory to your Windows `PATH`
- Update the preferred `husk.exe` path inside the script if your Houdini version or install location differs

## Sharing The Project

If you publish this project to GitHub, keep in mind that `last_used_config.json` is a local user-state file. Depending on how you want to distribute the project, you may prefer to exclude it from version control with a `.gitignore` entry.

A minimal `.gitignore` could look like this:

```gitignore
__pycache__/
*.pyc
last_used_config.json
```

## Limitations

- The current implementation is Windows-focused because the included launchers are `.cmd` and `.vbs` files.
- The UI depends on `husk` output for progress reporting. If a renderer or plugin does not emit progress lines, the live log will still update but the percentage may not move smoothly.
- Real render validation still depends on the local Houdini installation, renderer plugins, licenses, and scene-specific setup.

## Future Ideas

- Optional packaging as a standalone executable
- Better renderer/plugin diagnostics before launch
- Queue support for multiple scene submissions
- Exportable render reports after completion
