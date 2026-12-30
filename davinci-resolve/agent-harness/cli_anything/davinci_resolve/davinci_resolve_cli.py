#!/usr/bin/env python3
"""Agent-native CLI for DaVinci Resolve Studio's local scripting bridge."""

from __future__ import annotations

import hashlib
import json
import shlex
import sys
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import Any

import click

from .utils.config import default_config_path, save_config
from .utils import resolve_backend as backend
from .core import checks as chk
from .core import fusion as fx
from .core import effects as ef
from .core import retime as rt
from .core import markers as mk


def _json_default(value):
    return str(value)


def emit(ctx: click.Context, value: Any, message: str | None = None) -> Any:
    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(value, indent=2, default=_json_default))
    elif message:
        click.echo(message)
        if isinstance(value, (dict, list)):
            click.echo(json.dumps(value, indent=2, default=_json_default))
    elif isinstance(value, (dict, list)):
        click.echo(json.dumps(value, indent=2, default=_json_default))
    else:
        click.echo(value)
    return value


def command_guard(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except click.exceptions.Exit:
            raise  # a deliberate exit code; click's Exit is a RuntimeError and must not become an error payload
        except (backend.ResolveConnectionError, fx.FusionError, FileNotFoundError, ValueError, RuntimeError) as exc:
            ctx = click.get_current_context()
            payload = {"ok": False, "error": str(exc), "type": type(exc).__name__}
            if ctx.find_root().obj.get("json"):
                click.echo(json.dumps(payload, indent=2))
            else:
                click.echo(f"Error: {exc}", err=True)
            raise click.exceptions.Exit(1)

    return wrapped


def mutation(ctx: click.Context, action: str, details: dict[str, Any], callback):
    if ctx.find_root().obj.get("dry_run"):
        return emit(ctx, {"ok": True, "dry_run": True, "action": action, **details})
    result = callback()
    if result is False or result is None:
        raise RuntimeError(f"Resolve rejected mutation: {action}")
    project = backend.current_project(backend.connect(), required=False)
    if project is not None:
        backend.connect().GetProjectManager().SaveProject()
    return emit(ctx, {"ok": True, "dry_run": False, "action": action, **details, "result": result})


def _name_of(obj):
    return obj.GetName() if obj is not None else None


def _resolve_and_project():
    resolve = backend.connect()
    return resolve, backend.current_project(resolve)


@click.group(invoke_without_command=True)
@click.option("--json", "use_json", is_flag=True, help="Emit machine-readable JSON.")
@click.option("--dry-run", is_flag=True, help="Plan mutating commands without changing Resolve.")
@click.pass_context
def cli(ctx: click.Context, use_json: bool, dry_run: bool):
    """Control the installed DaVinci Resolve Studio desktop application.

    With no subcommand, starts an interactive REPL. The CLI uses Resolve's
    bundled local scripting bridge; it does not require a cloud API key.
    """
    ctx.ensure_object(dict)
    ctx.obj.update(json=use_json, dry_run=dry_run)
    if ctx.invoked_subcommand is None:
        ctx.invoke(repl)


@cli.command()
@click.pass_context
@command_guard
def doctor(ctx: click.Context):
    """Verify installed paths, desktop connection, and active project state."""
    paths = backend.path_status()
    connected = False
    app = None
    project = None
    error = None
    try:
        resolve = backend.connect()
        connected = True
        app = backend.application_info(resolve)
        current = backend.current_project(resolve, required=False)
        if current:
            active = current.GetCurrentTimeline()
            project = {
                "name": current.GetName(),
                "id": current.GetUniqueId(),
                "timeline_count": current.GetTimelineCount(),
                "current_timeline": active.GetName() if active else None,
            }
    except backend.ResolveConnectionError as exc:
        error = str(exc)
    healthy = all(paths[key] for key in ("resolve_exe_exists", "script_api_exists", "script_module_exists", "script_lib_exists")) and connected
    payload = {
        "ok": healthy,
        "backend": "local-installed-resolve-scripting-bridge",
        "cloud_api": False,
        "paths": paths,
        "desktop_session": {"connected": connected, "authenticated_by": "DaVinci Resolve desktop session" if connected else None, "error": error},
        "application": app,
        "project": project,
    }
    emit(ctx, payload)
    if not healthy:
        raise click.exceptions.Exit(1)


@cli.group()
def configure():
    """Configure installed Resolve paths."""


@configure.command("paths")
@click.option("--resolve-exe", type=click.Path(path_type=Path))
@click.option("--script-api", type=click.Path(path_type=Path))
@click.option("--script-lib", type=click.Path(path_type=Path))
@click.pass_context
@command_guard
def configure_paths(ctx, resolve_exe, script_api, script_lib):
    """Persist explicit application, scripting API, and bridge paths."""
    values = {
        "resolve_exe": str(resolve_exe.resolve()) if resolve_exe else None,
        "script_api": str(script_api.resolve()) if script_api else None,
        "script_lib": str(script_lib.resolve()) if script_lib else None,
    }
    if not any(values.values()):
        return emit(ctx, {"config_path": str(default_config_path()), "paths": backend.discover_paths()})
    for key, value in values.items():
        if value and not Path(value).exists():
            raise FileNotFoundError(f"{key} path not found: {value}")
    if ctx.find_root().obj.get("dry_run"):
        return emit(ctx, {"ok": True, "dry_run": True, "config_path": str(default_config_path()), "updates": values})
    path = save_config(values)
    emit(ctx, {"ok": True, "config_path": str(path), "paths": backend.discover_paths()})


@cli.group()
def auth():
    """Inspect the local desktop-session connection (no API key required)."""


@auth.command("status")
@click.pass_context
@command_guard
def auth_status(ctx):
    resolve = backend.connect()
    app = backend.application_info(resolve)
    emit(ctx, {"ok": True, "connected": True, "mode": "local_desktop_session", "credentials_required": False, "application": app})


@auth.command("connect")
@click.option("--launch", is_flag=True, help="Launch Resolve if it is not already running.")
@click.pass_context
@command_guard
def auth_connect(ctx, launch):
    launched = None
    try:
        resolve = backend.connect()
    except backend.ResolveConnectionError:
        if not launch:
            raise
        launched = backend.launch()
        raise RuntimeError(
            f"Resolve was launched as PID {launched['pid']}. Finish startup/sign-in, then run auth connect again."
        )
    emit(ctx, {"ok": True, "connected": True, "launched": launched, "application": backend.application_info(resolve)})


@cli.group()
def project():
    """List, inspect, open, create, save, import, and export projects."""


@project.command("list")
@click.pass_context
@command_guard
def project_list(ctx):
    manager = backend.connect().GetProjectManager()
    emit(ctx, {"folder": manager.GetCurrentFolder(), "projects": manager.GetProjectListInCurrentFolder(), "folders": manager.GetFolderListInCurrentFolder()})


@project.command("current")
@click.pass_context
@command_guard
def project_current(ctx):
    _, current = _resolve_and_project()
    emit(ctx, backend.project_summary(current))


@project.command("open")
@click.argument("name")
@click.pass_context
@command_guard
def project_open(ctx, name):
    resolve = backend.connect()
    # LoadProject returns None when Resolve refuses (no such project, or another script is
    # driving Resolve); mutation() turns None into a clean "rejected" error.
    return mutation(ctx, "project.open", {"name": name}, lambda: _name_of(resolve.GetProjectManager().LoadProject(name)))


@project.command("create")
@click.argument("name")
@click.option("--media-location", type=click.Path(path_type=Path))
@click.pass_context
@command_guard
def project_create(ctx, name, media_location):
    resolve = backend.connect()
    manager = resolve.GetProjectManager()
    return mutation(ctx, "project.create", {"name": name, "media_location": str(media_location) if media_location else None}, lambda: _name_of(manager.CreateProject(name, str(media_location) if media_location else None)))


@project.command("save")
@click.pass_context
@command_guard
def project_save(ctx):
    manager = backend.connect().GetProjectManager()
    return mutation(ctx, "project.save", {}, manager.SaveProject)


@project.command("export")
@click.argument("path", type=click.Path(path_type=Path))
@click.option("--with-stills/--without-stills", default=True)
@click.pass_context
@command_guard
def project_export(ctx, path, with_stills):
    resolve, current = _resolve_and_project()
    target = path.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    return mutation(ctx, "project.export", {"name": current.GetName(), "path": str(target), "with_stills": with_stills}, lambda: resolve.GetProjectManager().ExportProject(current.GetName(), str(target), with_stills))


@cli.group()
def media():
    """Inspect and import media pool assets."""


@media.command("list")
@click.pass_context
@command_guard
def media_list(ctx):
    _, current = _resolve_and_project()
    rows = backend.walk_folder(current.GetMediaPool().GetRootFolder())
    emit(ctx, {"count": len(rows), "items": rows})


@media.command("import")
@click.argument("paths", nargs=-1, required=True, type=click.Path(exists=True, path_type=Path))
@click.pass_context
@command_guard
def media_import(ctx, paths):
    _, current = _resolve_and_project()
    normalized = [str(path.resolve()) for path in paths]

    def execute():
        # Plain paths: the {"FilePath": ...} form is for image sequences (it needs StartIndex and EndIndex),
        # and Resolve answers it with an empty list for an ordinary file.
        items = current.GetMediaPool().ImportMedia(normalized) or []
        if len(items) < len(normalized):
            raise RuntimeError(f"Resolve imported {len(items)} of {len(normalized)} files")
        return [item.GetUniqueId() for item in items]

    return mutation(ctx, "media.import", {"paths": normalized}, execute)


@cli.group()
def timeline():
    """Inspect and edit timelines."""


@timeline.command("list")
@click.pass_context
@command_guard
def timeline_list(ctx):
    _, current = _resolve_and_project()
    rows = [backend.timeline_summary(current.GetTimelineByIndex(index)) for index in range(1, int(current.GetTimelineCount()) + 1)]
    emit(ctx, {"count": len(rows), "timelines": rows})


@timeline.command("current")
@click.pass_context
@command_guard
def timeline_current(ctx):
    _, current = _resolve_and_project()
    active = current.GetCurrentTimeline()
    if not active:
        raise RuntimeError("No timeline is currently open")
    emit(ctx, backend.timeline_summary(active))


@timeline.command("create")
@click.argument("name")
@click.option("--clip", "clips", multiple=True, help="Media item name, id, or exact file path.")
@click.option("--width", type=int, help="Timeline width in pixels (with --height); sets custom timeline settings.")
@click.option("--height", type=int, help="Timeline height in pixels (with --width).")
@click.option("--fps", help="Timeline frame rate, e.g. 30, 29.97 or '29.97 DF'. Empty timelines only.")
@click.pass_context
@command_guard
def timeline_create(ctx, name, clips, width, height, fps):
    """Create a timeline, optionally with its own size and frame rate (each read back)."""
    settings = mk.plan_settings(width, height, fps)
    if fps is not None and clips:
        raise ValueError("--fps needs an empty timeline: Resolve fixes a timeline's frame rate once it has clips")
    _, current = _resolve_and_project()
    pool = current.GetMediaPool()

    def execute():
        if clips:
            items = backend.find_media_items(current, clips)
            created = pool.CreateTimelineFromClips(name, [{"mediaPoolItem": item} for item in items])
        else:
            created = pool.CreateEmptyTimeline(name)
        if not created:
            return None
        applied = None
        if settings:
            try:
                applied = mk.apply_settings(created, settings)
            except Exception as exc:
                deleter = getattr(pool, "DeleteTimelines", None)
                removed = bool(callable(deleter) and deleter([created]))
                raise RuntimeError(f"{exc}; new timeline removed again: {removed}") from exc
        return {"id": created.GetUniqueId(), "start_frame": created.GetStartFrame(), "settings": applied}

    return mutation(ctx, "timeline.create", {"name": name, "clips": list(clips), "settings": settings}, execute)


@timeline.command("append")
@click.option("--clip", "clips", multiple=True, required=True, help="Media item name, id, or exact file path.")
@click.option("--start-frame", type=int)
@click.option("--end-frame", type=int)
@click.pass_context
@command_guard
def timeline_append(ctx, clips, start_frame, end_frame):
    _, current = _resolve_and_project()
    pool = current.GetMediaPool()

    def execute():
        items = backend.find_media_items(current, clips)
        infos = []
        for item in items:
            info = {"mediaPoolItem": item}
            if start_frame is not None:
                info["startFrame"] = start_frame
            if end_frame is not None:
                info["endFrame"] = end_frame
            infos.append(info)
        added = pool.AppendToTimeline(infos)
        return [item.GetUniqueId() for item in added] if added else None

    return mutation(ctx, "timeline.append", {"clips": list(clips), "start_frame": start_frame, "end_frame": end_frame}, execute)


@timeline.command("title")
@click.argument("title_name")
@click.option("--fusion", is_flag=True)
@click.pass_context
@command_guard
def timeline_title(ctx, title_name, fusion):
    """Insert a title at the playhead on V1.

    Resolve makes this a ripple insert on V1: everything after the playhead moves later by the
    title length. Use 'fusion place' to put a title on another track without moving anything.
    """
    _, current = _resolve_and_project()
    active = current.GetCurrentTimeline()
    if not active:
        raise RuntimeError("No timeline is currently open")

    def callback():
        item = active.InsertFusionTitleIntoTimeline(title_name) if fusion else active.InsertTitleIntoTimeline(title_name)
        return item.GetUniqueId() if item else None

    warning = "ripple insert on V1 at the playhead; use 'fusion place' to avoid moving the timeline"
    return mutation(ctx, "timeline.title", {"title_name": title_name, "fusion": fusion, "warning": warning}, callback)


@timeline.command("captions")
@click.option("--language", default="auto")
@click.option("--chars-per-line", type=int, default=42)
@click.pass_context
@command_guard
def timeline_captions(ctx, language, chars_per_line):
    resolve, current = _resolve_and_project()
    active = current.GetCurrentTimeline()
    if not active:
        raise RuntimeError("No timeline is currently open")
    language_value = getattr(resolve, f"AUTO_CAPTION_{language.upper()}", resolve.AUTO_CAPTION_AUTO)
    settings = {resolve.SUBTITLE_LANGUAGE: language_value, resolve.SUBTITLE_CHARS_PER_LINE: chars_per_line}
    return mutation(ctx, "timeline.captions", {"language": language, "chars_per_line": chars_per_line}, lambda: active.CreateSubtitlesFromAudio(settings))


@timeline.command("export")
@click.argument("path", type=click.Path(path_type=Path))
@click.option("--format", "export_format", type=click.Choice(["drt", "otio", "fcpxml", "csv", "edl"]), default="drt")
@click.pass_context
@command_guard
def timeline_export(ctx, path, export_format):
    resolve, current = _resolve_and_project()
    active = current.GetCurrentTimeline()
    if not active:
        raise RuntimeError("No timeline is currently open")
    target = path.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    export_type = {"drt": resolve.EXPORT_DRT, "otio": resolve.EXPORT_OTIO, "fcpxml": resolve.EXPORT_FCPXML_1_10, "csv": resolve.EXPORT_TEXT_CSV, "edl": resolve.EXPORT_EDL}[export_format]
    return mutation(ctx, "timeline.export", {"path": str(target), "format": export_format}, lambda: active.Export(str(target), export_type, resolve.EXPORT_NONE))


def _active_timeline():
    _, current = _resolve_and_project()
    active = current.GetCurrentTimeline()
    if not active:
        raise RuntimeError("No timeline is currently open")
    return active


def _read_cue_sheet(path: Path) -> dict[str, Any]:
    sheet = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(sheet, dict) or not isinstance(sheet.get("cues"), list) or "fps" not in sheet:
        raise ValueError(f"{path} is not a cue sheet (needs fps and a cues list; see motion-studio `motion cues`)")
    return sheet


@timeline.group("marker")
def timeline_marker():
    """Timeline markers: add, list, import a cue sheet, check one. Frames count from the timeline start."""


@timeline_marker.command("list")
@click.pass_context
@command_guard
def timeline_marker_list(ctx):
    """Every marker on the current timeline, with its record frame (start frame plus offset)."""
    active = _active_timeline()
    rows = mk.list_markers(active)
    emit(ctx, {"timeline": active.GetName(), "start_frame": active.GetStartFrame(), "count": len(rows), "markers": rows})


@timeline_marker.command("add")
@click.option("--frame", type=int, required=True, help="Frames from the timeline start (0 is the first frame).")
@click.option("--name", required=True)
@click.option("--color", type=click.Choice(mk.MARKER_COLORS), default="Blue", show_default=True)
@click.option("--note", default="")
@click.option("--duration", type=int, default=1, show_default=True, help="Length in frames.")
@click.option("--custom-data", default=None, help="Hidden data kept with the marker.")
@click.pass_context
@command_guard
def timeline_marker_add(ctx, frame, name, color, note, duration, custom_data):
    """Add one marker to the current timeline and read it back."""
    mk.plan_marker(frame, name, color, note, duration, custom_data)
    active = _active_timeline()
    return mutation(ctx, "timeline.marker.add", {"timeline": active.GetName(), "frame": frame, "name": name},
                    lambda: mk.add_marker(active, frame, name, color, note, duration, custom_data))


@timeline_marker.command("import")
@click.argument("cue_sheet", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--color", type=click.Choice(mk.MARKER_COLORS), default="Blue", show_default=True)
@click.option("--beats", is_flag=True, help="Also mark each beat as a duration marker (Green).")
@click.option("--replace", is_flag=True, help="First remove markers an earlier cue import added.")
@click.pass_context
@command_guard
def timeline_marker_import(ctx, cue_sheet, color, beats, replace):
    """One marker per cue of a Motion Studio cue sheet (`motion cues`), each read back."""
    sheet = _read_cue_sheet(cue_sheet)
    planned = mk.plan_cues(sheet, color, beats)
    active = _active_timeline()
    return mutation(ctx, "timeline.marker.import", {"timeline": active.GetName(), "cue_sheet": str(cue_sheet),
                                                    "markers": len(planned)},
                    lambda: mk.import_cues(active, sheet, color, beats, replace))


@timeline_marker.command("check")
@click.argument("cue_sheet", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.pass_context
@command_guard
def timeline_marker_check(ctx, cue_sheet):
    """Read only: exit 1 unless every cue in the sheet has a marker on its frame."""
    sheet = _read_cue_sheet(cue_sheet)
    active = _active_timeline()
    missing = mk.compare(active, sheet)
    emit(ctx, {"ok": not missing, "timeline": active.GetName(), "cues": len(sheet["cues"]), "missing": missing})
    if missing:
        raise click.exceptions.Exit(1)


@cli.group()
def fusion():
    """Place and edit Fusion titles, add comps and tools, and read inputs, without moving anything on the timeline."""


@fusion.command("carrier")
@click.option("--seconds", type=int, default=60, show_default=True)
@click.option("--width", type=int, default=1920, show_default=True)
@click.option("--height", type=int, default=1080, show_default=True)
@click.option("--fps", type=float, default=30.0, show_default=True)
@click.option("--out", type=click.Path(path_type=Path), help="Where to write it (default: the CLI's carrier cache).")
@click.pass_context
@command_guard
def fusion_carrier(ctx, seconds, width, height, fps, out):
    """Make the transparent carrier clip that 'fusion place' puts titles on. Needs ffmpeg."""
    target = Path(out) if out else fx.default_carrier_path(seconds, width, height, fps)
    details = {"path": str(target), "seconds": seconds, "size": [width, height], "fps": fps}
    if ctx.find_root().obj.get("dry_run"):
        return emit(ctx, {"ok": True, "dry_run": True, "action": "fusion.carrier", **details})
    fx.make_carrier(target, seconds, width, height, fps)
    return emit(ctx, {"ok": True, "action": "fusion.carrier", **details, "bytes": target.stat().st_size})


@fusion.command("export-template")
@click.argument("title_name")
@click.argument("path", type=click.Path(path_type=Path))
@click.pass_context
@command_guard
def fusion_export_template(ctx, title_name, path):
    """Export a Fusion title template's comp (for 'fusion place') via a throwaway timeline."""
    _, current = _resolve_and_project()
    target = path.resolve()
    return mutation(ctx, "fusion.export-template", {"title_name": title_name, "path": str(target)},
                    lambda: fx.export_template(current, title_name, target))


@fusion.command("place")
@click.argument("comp_path", type=click.Path(path_type=Path))
@click.option("--track", type=int, required=True, help="Video track index (V1 is refused without --allow-v1).")
@click.option("--at", "at", required=True, help="Record frame or HH:MM:SS:FF timecode.")
@click.option("--seconds", type=float, help="Length in seconds.")
@click.option("--frames", type=int, help="Length in frames.")
@click.option("--text", "texts", multiple=True, help="Tool=text: sets the tool's StyledText. Repeatable.")
@click.option("--set", "sets", multiple=True, help="Tool.Input=value (JSON values allowed). Repeatable.")
@click.option("--timeline", "timeline_name", help="Timeline name (default: the current timeline).")
@click.option("--carrier", type=click.Path(path_type=Path), help="Transparent carrier clip (default: made and cached).")
@click.option("--allow-v1", is_flag=True, help="Allow placing on V1.")
@click.option("--allow-overlap", is_flag=True, help="Allow placing over an existing item on the track.")
@click.pass_context
@command_guard
def fusion_place(ctx, comp_path, track, at, seconds, frames, texts, sets, timeline_name, carrier, allow_v1, allow_overlap):
    """Place a Fusion comp as a title on an exact track, frame and length, and set its text."""
    if (seconds is None) == (frames is None):
        raise ValueError("give exactly one of --seconds or --frames")
    assignments = [fx.parse_text(t) for t in texts] + [fx.parse_assignment(a) for a in sets]
    _, current = _resolve_and_project()
    timeline = fx.find_timeline(current, timeline_name)
    record = fx.parse_frame(at, timeline)
    length = frames if frames is not None else int(round(seconds * fx.fps_of(timeline)))
    details = {"comp": str(comp_path), "timeline": timeline.GetName(), "track": track, "record_frame": record,
               "frames": length, "set": [{"tool": t, "input": i, "value": v} for t, i, v in assignments]}
    return mutation(ctx, "fusion.place", details, lambda: fx.place(
        current, timeline, comp_path, track, record, length, assignments,
        carrier=carrier, allow_v1=allow_v1, allow_overlap=allow_overlap))


@fusion.command("tools")
@click.argument("item_ref")
@click.option("--timeline", "timeline_name")
@click.option("--comp", "comp_index", type=int, default=1, show_default=True)
@click.pass_context
@command_guard
def fusion_tools(ctx, item_ref, timeline_name, comp_index):
    """List the tools in an item's Fusion comp. ITEM_REF is a unique id or V<track>@<frame|timecode>."""
    _, current = _resolve_and_project()
    item = fx.find_item(fx.find_timeline(current, timeline_name), item_ref)
    emit(ctx, {"item": fx.item_summary(item), "tools": fx.tool_list(fx.comp_of(item, comp_index))})


@fusion.command("inputs")
@click.argument("item_ref")
@click.argument("tool_name")
@click.option("--timeline", "timeline_name")
@click.option("--comp", "comp_index", type=int, default=1, show_default=True)
@click.pass_context
@command_guard
def fusion_inputs(ctx, item_ref, tool_name, timeline_name, comp_index):
    """List a tool's inputs and current values."""
    _, current = _resolve_and_project()
    item = fx.find_item(fx.find_timeline(current, timeline_name), item_ref)
    emit(ctx, {"item": fx.item_summary(item), "tool": tool_name,
               "inputs": fx.input_list(fx.comp_of(item, comp_index), tool_name)})


@fusion.command("read")
@click.argument("item_ref")
@click.option("--tool", "tool_name", required=True, help="Tool name in the comp, e.g. MochaPro1.")
@click.option("--input", "inputs", multiple=True, required=True, help="Input id ('fusion inputs' lists them). Repeatable.")
@click.option("--frames", required=True, help="Comp frames: N, FIRST:LAST (inclusive) or FIRST:LAST:STEP.")
@click.option("--out", type=click.Path(path_type=Path), help="Also write every frame's values to this JSON file.")
@click.option("--timeline", "timeline_name")
@click.option("--comp", "comp_index", type=int, default=1, show_default=True)
@click.pass_context
@command_guard
def fusion_read(ctx, item_ref, tool_name, inputs, frames, out, timeline_name, comp_index):
    """Read a tool's inputs at every frame of a range, e.g. a tracker's corner Points. Read only."""
    frame_list = fx.parse_frames(frames)
    _, current = _resolve_and_project()
    item = fx.find_item(fx.find_timeline(current, timeline_name), item_ref)
    data = {"item": fx.item_summary(item), **fx.read_inputs(fx.comp_of(item, comp_index), tool_name, inputs, frame_list)}
    if out:
        target = Path(out).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return emit(ctx, {"ok": True, "item": data["item"]["id"], "tool": tool_name, "inputs": list(inputs),
                          "frames": len(frame_list), "out": str(target)})
    return emit(ctx, data)


@fusion.command("add-comp")
@click.argument("item_ref")
@click.option("--timeline", "timeline_name")
@click.option("--allow-v1", is_flag=True, help="Allow adding a comp to an item on V1, the program track.")
@click.pass_context
@command_guard
def fusion_add_comp(ctx, item_ref, timeline_name, allow_v1):
    """Add a new Fusion comp (MediaIn > MediaOut) to a timeline item and read it back."""
    _, current = _resolve_and_project()
    item = fx.find_item(fx.find_timeline(current, timeline_name), item_ref)
    track = item.GetTrackTypeAndIndex() if hasattr(item, "GetTrackTypeAndIndex") else None
    if track and int(track[1]) == 1 and not allow_v1:
        raise fx.FusionError("refusing to change an item on V1, the program track; pass --allow-v1 to override")
    return mutation(ctx, "fusion.add_comp", {"item": item.GetUniqueId(), "comps_before": item.GetFusionCompCount()},
                    lambda: fx.add_comp(item))


@fusion.command("set")
@click.argument("item_ref")
@click.option("--text", "texts", multiple=True, help="Tool=text. Repeatable.")
@click.option("--set", "sets", multiple=True, help="Tool.Input=value. Repeatable.")
@click.option("--timeline", "timeline_name")
@click.option("--comp", "comp_index", type=int, default=1, show_default=True)
@click.pass_context
@command_guard
def fusion_set(ctx, item_ref, texts, sets, timeline_name, comp_index):
    """Set text or inputs on an item's Fusion comp and read them back."""
    assignments = [fx.parse_text(t) for t in texts] + [fx.parse_assignment(a) for a in sets]
    if not assignments:
        raise ValueError("nothing to set: give --text or --set")
    _, current = _resolve_and_project()
    item = fx.find_item(fx.find_timeline(current, timeline_name), item_ref)
    details = {"item": item.GetUniqueId(), "set": [{"tool": t, "input": i, "value": v} for t, i, v in assignments]}
    return mutation(ctx, "fusion.set", details, lambda: fx.set_inputs(fx.comp_of(item, comp_index), assignments))


@fusion.command("add-tool")
@click.argument("item_ref")
@click.argument("reg_id")
@click.option("--name", help="Name for the new tool (refused if Fusion picks another).")
@click.option("--before", "before", help="Wire the tool onto this tool's main input, e.g. MediaOut1.")
@click.option("--set", "sets", multiple=True, help="Input=value on the new tool. Repeatable.")
@click.option("--timeline", "timeline_name")
@click.option("--comp", "comp_index", type=int, default=1, show_default=True)
@click.option("--allow-v1", is_flag=True, help="Allow changing a comp on V1, the program track.")
@click.pass_context
@command_guard
def fusion_add_tool(ctx, item_ref, reg_id, name, before, sets, timeline_name, comp_index, allow_v1):
    """Add a tool to an item's Fusion comp: a Fusion tool, Fuse or OFX plug-in such as Continuum
    (REG_ID like ofx.com.borisfx.bcc_dft.ofx.filmGlow). Reads back the wiring and every input set."""
    assignments = [fx.parse_tool_assignment(a) for a in sets]
    _, current = _resolve_and_project()
    item = fx.find_item(fx.find_timeline(current, timeline_name), item_ref)
    track = item.GetTrackTypeAndIndex() if hasattr(item, "GetTrackTypeAndIndex") else None
    if track and int(track[1]) == 1 and not allow_v1:
        raise fx.FusionError("refusing to change a comp on V1, the program track; pass --allow-v1 to override")
    details = {"item": item.GetUniqueId(), "reg_id": reg_id, "name": name, "before": before,
               "set": [{"input": i, "value": v} for i, v in assignments]}
    return mutation(ctx, "fusion.add_tool", details,
                    lambda: fx.add_tool(fx.comp_of(item, comp_index), reg_id, name, before, assignments))


@fusion.command("export")
@click.argument("item_ref")
@click.argument("path", type=click.Path(path_type=Path))
@click.option("--timeline", "timeline_name")
@click.option("--comp", "comp_index", type=int, default=1, show_default=True)
@click.pass_context
@command_guard
def fusion_export(ctx, item_ref, path, timeline_name, comp_index):
    """Export an item's Fusion comp to a .comp file."""
    _, current = _resolve_and_project()
    item = fx.find_item(fx.find_timeline(current, timeline_name), item_ref)
    target = path.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    return mutation(ctx, "fusion.export", {"item": item.GetUniqueId(), "path": str(target)},
                    lambda: str(target) if item.ExportFusionComp(str(target), comp_index) else None)


@fusion.command("import")
@click.argument("item_ref")
@click.argument("path", type=click.Path(exists=True, path_type=Path))
@click.option("--timeline", "timeline_name")
@click.pass_context
@command_guard
def fusion_import(ctx, item_ref, path, timeline_name):
    """Import a .comp onto an item and fit its range to the item's length."""
    _, current = _resolve_and_project()
    item = fx.find_item(fx.find_timeline(current, timeline_name), item_ref)

    def execute():
        before = int(item.GetFusionCompCount() or 0)
        comp = item.ImportFusionComp(str(path.resolve()))
        after = int(item.GetFusionCompCount() or 0)
        if comp is None or after != before + 1:  # Resolve can hand back a comp it never attached
            raise fx.FusionError(f"Resolve did not attach {path.name} to {item.GetName()} (comps {before} -> {after})")
        comp.SetAttrs({"COMPN_GlobalEnd": float(item.GetDuration() - 1)})
        return fx.item_summary(item)

    return mutation(ctx, "fusion.import", {"item": item.GetUniqueId(), "path": str(path.resolve())}, execute)


def _plan_or_run(ctx, action: str, details: dict[str, Any], run):
    """Read-only checks: they write image files and never change Resolve, so no project save."""
    if ctx.find_root().obj.get("dry_run"):
        return emit(ctx, {"ok": True, "dry_run": True, "action": action, **details})
    return emit(ctx, {"ok": True, "action": action, **run()})


@cli.group()
def export():
    """Pictures of a timeline without rendering it (Resolve 21.2). Read only."""


@export.command("thumbnails")
@click.argument("path", type=click.Path(path_type=Path))
@click.option("--at", "refs", multiple=True, required=True,
              help="Record frame, HH:MM:SS:FF, or +N (offset from the timeline start). Repeatable.")
@click.option("--label", "labels", multiple=True, help="Cell label, in --at order (default: the offset's timecode).")
@click.option("--max-dimension", type=int, default=chk.DEFAULT_SHEET_MAX, show_default=True)
@click.option("--quality", type=int, default=90, show_default=True)
@click.option("--timeline", "timeline_name")
@click.pass_context
@command_guard
def export_thumbnails(ctx, path, refs, labels, max_dimension, quality, timeline_name):
    """One labelled contact sheet of a timeline's frames. Offsets are range-checked first."""
    _, current = _resolve_and_project()
    timeline = fx.find_timeline(current, timeline_name)
    cells = chk.thumbnail_cells(timeline, refs, labels)
    target = path.resolve()
    details = {"timeline": timeline.GetName(), "path": str(target), "cells": cells, "max_dimension": max_dimension}
    return _plan_or_run(ctx, "export.thumbnails", details, lambda: {
        "timeline": timeline.GetName(), **chk.export_thumbnails(timeline, cells, target, max_dimension, quality)})


@export.command("frame")
@click.argument("path", type=click.Path(path_type=Path))
@click.option("--at", "ref", required=True, help="Record frame, HH:MM:SS:FF, or +N (offset from the timeline start).")
@click.option("--roi", nargs=4, type=float, help="Normalized region X Y W H, for example 0 0.7 1 0.3 for the lower third.")
@click.option("--max-dimension", type=int, default=chk.DEFAULT_FRAME_MAX, show_default=True)
@click.option("--quality", type=int, default=92, show_default=True)
@click.option("--timeline", "timeline_name")
@click.pass_context
@command_guard
def export_frame(ctx, path, ref, roi, max_dimension, quality, timeline_name):
    """One frame, or a region of it, at a capped size."""
    _, current = _resolve_and_project()
    timeline = fx.find_timeline(current, timeline_name)
    offset, region = chk.offset_of(timeline, ref), chk.parse_roi(roi)
    target = path.resolve()
    details = {"timeline": timeline.GetName(), "path": str(target), "frameOffset": offset, "roi": region or None,
               "max_dimension": max_dimension}
    return _plan_or_run(ctx, "export.frame", details, lambda: {
        "timeline": timeline.GetName(), **chk.export_frame(timeline, offset, target, region, max_dimension, quality)})


@cli.group()
def grade():
    """Read Color page grades back (Resolve 21.2). Read only: nothing here sets a grade."""


@grade.command("cdl")
@click.option("--track", type=int, default=1, show_default=True, help="Video track to read (V1 is fine: this only reads).")
@click.option("--timeline", "timeline_name")
@click.option("--fail-on-grade", is_flag=True, help="Exit 1 when any enabled node is not neutral.")
@click.pass_context
@command_guard
def grade_cdl(ctx, track, timeline_name, fail_on_grade):
    """Every node's CDL and enabled state for each item on a track, and which items carry a grade."""
    _, current = _resolve_and_project()
    result = chk.track_grades(fx.find_timeline(current, timeline_name), track)
    emit(ctx, result)
    if fail_on_grade and result["graded"]:
        raise click.exceptions.Exit(1)


@timeline.group("retime")
def timeline_retime():
    """Clip speed, retime process and motion estimation (Speed Warp) for one item, read back."""


_ITEM_HELP = "Item on the track: 1-based index (2), unique id (id:...), or a record frame it covers (@86460)."


@timeline_retime.command("get")
@click.option("--track", type=int, required=True, help="Video track number (V1 = 1).")
@click.option("--item", "item_ref", required=True, help=_ITEM_HELP)
@click.option("--timeline", "timeline_name")
@click.pass_context
@command_guard
def timeline_retime_get(ctx, track, item_ref, timeline_name):
    """Read an item's speed, retime process and motion estimation."""
    resolve, current = _resolve_and_project()
    item = rt.find_item(fx.find_timeline(current, timeline_name), track, item_ref)
    return emit(ctx, {"ok": True, **rt.read(resolve, item)})


@timeline_retime.command("set")
@click.option("--track", type=int, required=True, help="Video track number (V1 = 1).")
@click.option("--item", "item_ref", required=True, help=_ITEM_HELP)
@click.option("--speed", type=float, help="Clip speed in percent: 25 is quarter speed, 0 freezes.")
@click.option("--process", type=click.Choice(sorted(rt.RETIME)), help="Retime process.")
@click.option("--motion", type=click.Choice(sorted(rt.MOTION)), help="Motion estimation; Speed Warp needs optical-flow.")
@click.option("--ripple", is_flag=True, help="Ripple the timeline on a speed change (off by default).")
@click.option("--pitch-correction/--no-pitch-correction", "pitch", default=None)
@click.option("--timeline", "timeline_name")
@click.pass_context
@command_guard
def timeline_retime_set(ctx, track, item_ref, speed, process, motion, ripple, pitch, timeline_name):
    """Set speed, retime process and motion estimation on one item, then read all three back."""
    resolve, current = _resolve_and_project()
    item = rt.find_item(fx.find_timeline(current, timeline_name), track, item_ref)
    before = rt.read(resolve, item)
    rt.plan(before, speed, process, motion)
    details = {"item": before["id"], "track": track, "before": before,
               "request": {"speed": speed, "process": process, "motion": motion, "ripple": ripple}}
    return mutation(ctx, "timeline.retime.set", details,
                    lambda: rt.apply(resolve, item, speed, process, motion, ripple, pitch))


@cli.group()
def effects():
    """The clip effects Resolve can apply (Resolve 21.1.2 and later)."""


@effects.command("list")
@click.option("--category", type=click.Choice(ef.EFFECT_CATEGORIES), help="fusion, ofx or audio.")
@click.option("--match", help="Case-insensitive text in the effect's name or id.")
@click.option("--media-type", type=click.Choice(ef.MEDIA_TYPES), default="video", show_default=True)
@click.pass_context
@command_guard
def effects_list(ctx, category, match, media_type):
    """List effects from resolve.GetEffectsList: category, id (for `effect add --id`) and name."""
    rows = ef.list_effects(backend.connect(), media_type, category, match)
    return emit(ctx, {"ok": True, "count": len(rows), "effects": rows})


_CLIP_REF = "ITEM_REF is a clip's unique id or V<track>@<frame|timecode>, e.g. V2@01:00:04:00."


def _clip_on_track(timeline_name, item_ref, allow_v1):
    resolve, current = _resolve_and_project()
    timeline = fx.find_timeline(current, timeline_name)
    clip, track = ef.find_clip(timeline, item_ref)
    if track == 1 and not allow_v1:
        raise fx.FusionError("refusing to change a clip on V1, the program track; pass --allow-v1 to override")
    return resolve, timeline, clip, track


@cli.group()
def transition():
    """Edit page transitions placed by script and read back (Resolve 21.1.2 and later)."""


@transition.command("add", epilog=_CLIP_REF)
@click.argument("item_ref")
@click.option("--type", "type_name", required=True, help="Transition name as Resolve lists it, e.g. 'Cross Dissolve'.")
@click.option("--category", type=click.Choice(ef.TRANSITION_CATEGORIES), default="simple", show_default=True)
@click.option("--position", type=click.Choice(ef.POSITIONS), default="end", show_default=True,
              help="Which edge of the clip.")
@click.option("--alignment", type=click.Choice(ef.ALIGNMENTS), default="center", show_default=True)
@click.option("--frames", type=int, required=True, help="Duration in frames; the clip needs handles to cover it.")
@click.option("--timeline", "timeline_name")
@click.option("--allow-v1", is_flag=True, help="Allow a transition on V1, the program track.")
@click.pass_context
@command_guard
def transition_add(ctx, item_ref, type_name, category, position, alignment, frames, timeline_name, allow_v1):
    """Add a transition to one edge of a clip. Re-queries the track and reads back start, end and
    duration from Resolve, corrects a wrong duration once, checks no clip moved, and removes the
    transition again if any check fails."""
    options = ef.plan_transition(type_name, category, position, alignment, frames)
    _, timeline, clip, track = _clip_on_track(timeline_name, item_ref, allow_v1)
    details = {"clip": str(clip.GetUniqueId()), "track": track, "request": options}
    return mutation(ctx, "transition.add", details,
                    lambda: ef.add_transition(timeline, clip, track, type_name, category, position, alignment, frames))


@cli.group()
def effect():
    """Clip effects applied to one item and read back (Resolve 21.1.2 and later)."""


@effect.command("add", epilog=_CLIP_REF)
@click.argument("item_ref")
@click.option("--category", type=click.Choice(ef.EFFECT_CATEGORIES), required=True)
@click.option("--id", "effect_id", required=True, help="Effect id from `effects list`.")
@click.option("--set", "sets", multiple=True,
              help="Input=value (the effect's one tool) or Tool.Input=value; fusion effects only. Repeatable.")
@click.option("--timeline", "timeline_name")
@click.option("--allow-v1", is_flag=True, help="Allow an effect on V1, the program track.")
@click.pass_context
@command_guard
def effect_add(ctx, item_ref, category, effect_id, sets, timeline_name, allow_v1):
    """Apply a clip effect, read it back from GetEffects, set any inputs through its Fusion comp and
    read them back. Removes the effect again if any check fails."""
    assignments = [ef.parse_effect_assignment(a) for a in sets]
    resolve, _, clip, track = _clip_on_track(timeline_name, item_ref, allow_v1)
    details = {"clip": str(clip.GetUniqueId()), "track": track, "category": category, "id": effect_id,
               "set": [{"tool": t, "input": i, "value": v} for t, i, v in assignments]}
    return mutation(ctx, "effect.add", details,
                    lambda: ef.add_effect(resolve, clip, category, effect_id, assignments))


@cli.group()
def render():
    """Configure and operate Resolve's native render queue."""


@render.command("capabilities")
@click.option("--format", "format_name")
@click.pass_context
@command_guard
def render_capabilities(ctx, format_name):
    _, current = _resolve_and_project()
    formats = current.GetRenderFormats()
    payload = {"presets": current.GetRenderPresetList(), "formats": formats, "current": current.GetCurrentRenderFormatAndCodec(), "resolutions": current.GetRenderResolutions()}
    if format_name:
        extension = formats.get(format_name, format_name)
        payload["codecs"] = current.GetRenderCodecs(extension)
    emit(ctx, payload)


@render.command("jobs")
@click.pass_context
@command_guard
def render_jobs(ctx):
    _, current = _resolve_and_project()
    jobs = current.GetRenderJobList() or []
    emit(ctx, {"count": len(jobs), "rendering": current.IsRenderingInProgress(), "jobs": jobs})


@render.command("add")
@click.option("--preset")
@click.option("--target-dir", required=True, type=click.Path(path_type=Path))
@click.option("--custom-name")
@click.option("--format", "format_name")
@click.option("--codec")
@click.pass_context
@command_guard
def render_add(ctx, preset, target_dir, custom_name, format_name, codec):
    _, current = _resolve_and_project()
    target = target_dir.resolve()

    def execute():
        target.mkdir(parents=True, exist_ok=True)
        if preset and not current.LoadRenderPreset(preset):
            raise RuntimeError(f"Render preset not found or could not be loaded: {preset}")
        if format_name and codec and not current.SetCurrentRenderFormatAndCodec(format_name, codec):
            raise RuntimeError(f"Resolve rejected format/codec: {format_name}/{codec}")
        settings = {"TargetDir": str(target), "SelectAllFrames": 1}
        if custom_name:
            settings["CustomName"] = custom_name
        if not current.SetRenderSettings(settings):
            raise RuntimeError("Resolve rejected render settings")
        return current.AddRenderJob()

    return mutation(ctx, "render.add", {"preset": preset, "target_dir": str(target), "custom_name": custom_name, "format": format_name, "codec": codec}, execute)


@render.command("start")
@click.argument("job_ids", nargs=-1)
@click.option("--interactive", is_flag=True)
@click.pass_context
@command_guard
def render_start(ctx, job_ids, interactive):
    _, current = _resolve_and_project()
    selected = list(job_ids) or [job.get("JobId") for job in (current.GetRenderJobList() or []) if job.get("JobId")]
    if not selected:
        raise ValueError("No render jobs are queued")
    return mutation(ctx, "render.start", {"job_ids": selected, "interactive": interactive}, lambda: current.StartRendering(selected, interactive))


@render.command("status")
@click.argument("job_id", required=False)
@click.pass_context
@command_guard
def render_status(ctx, job_id):
    _, current = _resolve_and_project()
    if job_id:
        return emit(ctx, {"rendering": current.IsRenderingInProgress(), "job_id": job_id, "status": current.GetRenderJobStatus(job_id)})
    jobs = current.GetRenderJobList() or []
    emit(ctx, {"rendering": current.IsRenderingInProgress(), "jobs": [{"job": job, "status": current.GetRenderJobStatus(job.get("JobId")) if job.get("JobId") else None} for job in jobs]})


def _preview_root() -> Path:
    return Path.home() / ".cli-anything" / "previews" / "davinci-resolve"


@cli.group()
def preview():
    """Publish truthful preview bundles from Resolve's native current frame."""


@preview.command("recipes")
@click.pass_context
def preview_recipes(ctx):
    emit(ctx, {"recipes": [{"name": "current-frame", "artifacts": ["hero", "pipeline-json"], "source": "Resolve ExportCurrentFrameAsStill"}]})


@preview.command("capture")
@click.option("--recipe", type=click.Choice(["current-frame"]), default="current-frame")
@click.option("--output-dir", type=click.Path(path_type=Path))
@click.option("--label")
@click.pass_context
@command_guard
def preview_capture(ctx, recipe, output_dir, label):
    resolve, current = _resolve_and_project()
    timeline_obj = current.GetCurrentTimeline()
    if not timeline_obj:
        raise RuntimeError("No timeline is currently open")
    now = datetime.now(timezone.utc)
    source = {"project": current.GetName(), "project_id": current.GetUniqueId(), "timeline": timeline_obj.GetName(), "timeline_id": timeline_obj.GetUniqueId(), "timecode": timeline_obj.GetCurrentTimecode()}
    fingerprint = hashlib.sha256(json.dumps(source, sort_keys=True).encode()).hexdigest()
    bundle = (output_dir or _preview_root() / current.GetUniqueId() / recipe / now.strftime("%Y%m%dT%H%M%SZ-%f")).resolve()
    artifacts = bundle / "artifacts"
    if ctx.find_root().obj.get("dry_run"):
        return emit(ctx, {"ok": True, "dry_run": True, "recipe": recipe, "bundle_dir": str(bundle), "source": source})
    artifacts.mkdir(parents=True, exist_ok=False)
    still = artifacts / "current-frame.jpg"
    # Resolve 21 only permits ExportCurrentFrameAsStill from an edit-capable
    # page. Preserve the operator's current page around the native export.
    previous_page = resolve.GetCurrentPage()
    exported = False
    try:
        if previous_page not in {"edit", "cut", "color", "fusion"}:
            resolve.OpenPage("edit")
        exported = bool(current.ExportCurrentFrameAsStill(str(still)))
    finally:
        if previous_page and resolve.GetCurrentPage() != previous_page:
            resolve.OpenPage(previous_page)
    if not exported or not still.is_file():
        raise RuntimeError("Resolve did not export the current frame; place the playhead on a visible video frame")
    pipeline_path = artifacts / "timeline.json"
    pipeline_path.write_text(json.dumps(backend.timeline_summary(timeline_obj), indent=2, default=_json_default), encoding="utf-8")
    manifest = {
        "protocol": "preview-bundle/v1", "bundle_id": bundle.name, "created_at": now.isoformat(), "recipe": recipe,
        "source": source, "source_fingerprint": fingerprint,
        "artifacts": [
            {"artifact_id": "current-frame", "role": "hero", "kind": "image", "media_type": "image/jpeg", "path": "artifacts/current-frame.jpg", "label": label or "Current Resolve frame", "bytes": still.stat().st_size},
            {"artifact_id": "timeline-state", "role": "pipeline-json", "kind": "json", "media_type": "application/json", "path": "artifacts/timeline.json", "label": "Timeline state", "bytes": pipeline_path.stat().st_size},
        ],
    }
    summary = {"headline": label or f"{current.GetName()} / {timeline_obj.GetName()}", "facts": source, "warnings": []}
    (bundle / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    (bundle / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    latest = bundle.parent / "latest.json"
    latest.write_text(json.dumps({"bundle_dir": str(bundle), "manifest_path": str(bundle / "manifest.json"), "updated_at": now.isoformat()}, indent=2), encoding="utf-8")
    emit(ctx, {"ok": True, "status": "created", "bundle_dir": str(bundle), "manifest_path": str(bundle / "manifest.json"), "summary_path": str(bundle / "summary.json"), "artifact_count": 2})


@preview.command("latest")
@click.option("--project-id")
@click.option("--recipe", default="current-frame")
@click.pass_context
@command_guard
def preview_latest(ctx, project_id, recipe):
    if not project_id:
        _, current = _resolve_and_project()
        project_id = current.GetUniqueId()
    latest = _preview_root() / project_id / recipe / "latest.json"
    if not latest.is_file():
        raise FileNotFoundError(f"No preview exists: {latest}")
    emit(ctx, json.loads(latest.read_text(encoding="utf-8")))


@cli.command()
@click.pass_context
def repl(ctx):
    """Start an interactive command loop."""
    from prompt_toolkit import prompt
    from prompt_toolkit.history import FileHistory

    history = Path.home() / ".cli-anything" / "davinci-resolve-history"
    history.parent.mkdir(parents=True, exist_ok=True)
    click.echo("DaVinci Resolve CLI. Type 'help' or 'exit'.")
    while True:
        try:
            line = prompt("davinci> ", history=FileHistory(str(history))).strip()
        except (EOFError, KeyboardInterrupt):
            click.echo()
            break
        if not line:
            continue
        if line in {"exit", "quit"}:
            break
        if line == "help":
            click.echo(ctx.parent.get_help())
            continue
        try:
            args = shlex.split(line, posix=sys.platform != "win32")
            cli.main(args=args, prog_name="davinci", standalone_mode=False, obj=ctx.find_root().obj)
        except Exception as exc:
            click.echo(f"Error: {exc}", err=True)


def main():
    cli()


if __name__ == "__main__":
    main()
