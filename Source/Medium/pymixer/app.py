"""PyMixer: mesh viewer/editor (STL/OBJ/PLY) with an interactive plane-cut
tool, running natively inside the Djinn Bin window.

This is not a spawned PyQt window/process. The 3D view is real VTK
rendering (same engine pyvistaqt used for the old standalone version) --
but it's driven off-screen and blitted into a plain Tk Label as an image,
rather than using VTK's native vtkTkRenderWindowInteractor widget. That
widget needs a compiled libvtkRenderingTk module that the standard `pip
install vtk` wheels don't ship (confirmed by testing here: importing it
raises "couldn't load file libvtkRenderingTk.so" even with vtk/pyvista
freshly installed), so it can't be relied on. Off-screen rendering has no
such gap -- it's part of the normal OpenGL2 module every pyvista install
already needs.

Mouse events on the Tk label are converted to VTK's own event calls
(LeftButtonPressEvent, MouseMoveEvent, etc., the same calls VTK's own Tk
widget makes internally) and fed into a vtkGenericRenderWindowInteractor.
Plain left-button drags use a Z-up turntable camera, while VTK's interactor
style handles pan, zoom and the existing modified-button controls. Plane
Cut's own gizmo has priority over camera movement. After
each event marks the view dirty, and a fixed-cadence timer (~60fps)
redraws it when dirty -- a timer tick rather than root.after_idle(),
since idle never actually arrives during a fast mouse drag and
after_idle-based redraws lag behind until the drag stops.
"""

import json
import math
import os
import queue
import subprocess
import sys
import threading
import uuid
import tkinter as tk
from tkinter import filedialog

import aio_djinn
import aio_paths
import theme

try:
    import numpy as np
    from PIL import Image, ImageTk
    import pyvista as pv
    # Side-effect imports: register VTK's OpenGL2 rendering + interaction
    # style factories with the object factory. Required once per process.
    import vtkmodules.vtkRenderingOpenGL2  # noqa: F401
    import vtkmodules.vtkInteractionStyle  # noqa: F401
    from vtkmodules.vtkRenderingCore import (
        vtkActor, vtkPolyDataMapper, vtkRenderer, vtkRenderWindow, vtkWindowToImageFilter, vtkPropPicker,
    )
    from vtkmodules.vtkCommonTransforms import vtkTransform
    from vtkmodules.vtkFiltersSources import (
        vtkArrowSource, vtkCubeSource, vtkCylinderSource, vtkPlaneSource, vtkParametricFunctionSource,
    )
    # vtkParametricTorus lives in VTK's ComputationalGeometry module, not
    # vtkFiltersSources. Importing it from the latter breaks with current
    # VTK wheels even though VTK itself is installed correctly.
    from vtkmodules.vtkCommonComputationalGeometry import vtkParametricTorus
    from vtkmodules.vtkRenderingUI import vtkGenericRenderWindowInteractor
    from vtkmodules.vtkInteractionStyle import vtkInteractorStyleTrackballCamera
    from vtkmodules.vtkInteractionWidgets import vtkImplicitPlaneWidget
    from vtkmodules.util.numpy_support import vtk_to_numpy
    from vtkmodules.vtkIOGeometry import vtkOBJWriter, vtkSTLWriter
    from vtkmodules.vtkIOPLY import vtkPLYWriter
    _IMPORT_ERROR = None
except Exception as e:  # pragma: no cover - environment dependent
    _IMPORT_ERROR = e

NAME = "PyMixer"
MESH_TYPES = (".stl", ".obj", ".ply")
MESH_FILETYPES = [("3D Mesh Files", "*.stl *.obj *.ply")]
HISTORY_LIMIT = 20


def check_file(path):
    """The one check for Open, drop and Send to. Returns (why_not, is_ascii)."""
    ending = os.path.splitext(path)[1].lower()
    if ending not in MESH_TYPES:
        return "PyMixer only takes .stl, .obj and .ply models.", False
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            head = f.read(512)
            if ending == ".ply":
                if head.startswith(b"ply") and b"format " in head:
                    return None, b"format ascii" in head
                return "The name ends in .ply, but this is not a PLY model.", False
            if ending == ".stl":
                if len(head) >= 84 and size >= 84 + 50 * int.from_bytes(head[80:84], "little") \
                        and int.from_bytes(head[80:84], "little") > 0:
                    return None, False
                if head.lstrip().startswith(b"solid") and b"\x00" not in head:
                    return None, True
                return "The name ends in .stl, but this is not an STL model.", False
            f.seek(0)
            has_points = False
            for line in f:
                if b"\x00" in line:
                    return "This is a binary file, not an OBJ model.", False
                has_points = has_points or line.lstrip().startswith(b"v ")
            return (None if has_points else "This OBJ file has no points in it."), True
    except OSError as exc:
        return f"Could not read it: {exc}", False


WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "worker.py")


def start_worker(argument, **pipes):
    """A separate Python for heavy work. It can be killed at any moment."""
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in sys.path if p))
    return subprocess.Popen([sys.executable, WORKER, argument], env=env, text=True,
                            errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                            **pipes)


def end_process(process):
    if process and process.poll() is None:
        process.kill()
        process.wait()


def remove_files(paths):
    for path in paths:
        try:
            os.remove(path)
        except OSError:
            pass


def _hex_to_rgb01(hex_color):
    hex_color = hex_color.lstrip("#")
    return tuple(int(hex_color[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


def turntable_orbit(camera, dx, dy, width, height):
    """Orbit around the focal point with a fixed world-Z up direction.

    Mouse movement is in Tk coordinates (Y increases down). The orbit changes
    only the camera, never model geometry. Clamp pitch at the poles so the
    view cannot flip or acquire unintended roll.
    """
    if not (dx or dy):
        return
    focus = np.asarray(camera.GetFocalPoint(), dtype=float)
    offset = np.asarray(camera.GetPosition(), dtype=float) - focus
    distance = float(np.linalg.norm(offset))
    if not math.isfinite(distance) or distance < 1e-9:
        return
    yaw = math.atan2(float(offset[1]), float(offset[0]))
    pitch = math.atan2(float(offset[2]), math.hypot(float(offset[0]), float(offset[1])))
    sensitivity = math.pi / max(min(width, height), 200)
    yaw -= dx * sensitivity
    limit = math.radians(89.0)
    pitch = max(-limit, min(limit, pitch + dy * sensitivity))
    horizontal = distance * math.cos(pitch)
    position = focus + np.array((
        horizontal * math.cos(yaw),
        horizontal * math.sin(yaw),
        distance * math.sin(pitch),
    ))
    camera.SetPosition(*position)
    camera.SetViewUp(0.0, 0.0, 1.0)
    camera.OrthogonalizeViewUp()


def build(parent, root):
    container = theme.Frame(parent)
    container.load = lambda path: None

    if _IMPORT_ERROR is not None:
        theme.Label(
            container,
            text=(
                "PyMixer needs the 'pyvista', 'vtk', 'numpy' and 'Pillow' packages.\n"
                f"Reason: {_IMPORT_ERROR}\n\n"
                "Remove PyMixer in Djinn Bin and add it again, with internet on."
            ),
            muted=True, wraplength=640, justify="left",
        ).pack(padx=24, pady=24, anchor="w")
        return container, None

    state = {
        "mesh": None,
        "preview_mesh": None,
        "history": [],
        "history_idx": -1,
        "src": None,          # the file the model came from
        "ascii": False,
        "pristine": False,    # True while the model is exactly the opened file
        "version": 0,         # goes up every time the model on screen changes
        "job": None,          # the running load or export
        "cutter": None,       # the process that works out cut previews
        "cut": None,          # its files and newest request
        "send_job": None,
        "queued": None,
        "draft_wait": None,   # a real edit not yet on disk
        "draft_ticket": 0,
        "send_after": None,
        "send_busy": False,
        "send_ready": (None, None),
        "plane_widget": None,
        "plane_origin": np.array((0.0, 0.0, 0.0), dtype=float),
        "plane_normal": np.array((0.0, 0.0, 1.0), dtype=float),
        "plane_size": 1.0,
        "plane_actor": None,
        "cutting": False,
        "alive": True,
        "photo": None,        # keep a reference so Tk doesn't GC the image
        "render_pending": False,
        "size": (0, 0),
        "gizmo": None,
        "gizmo_drag": None,
        "orbit_mouse": None,
    }

    # ------------------------------------------------------------------
    # Layout: sidebar (left) + rendered view (right)
    # ------------------------------------------------------------------
    main_row = theme.Frame(container)
    main_row.pack(fill="both", expand=True)

    sidebar = theme.Panel(main_row, width=230)
    sidebar.pack(side="left", fill="y")
    sidebar.pack_propagate(False)

    view_frame = theme.Frame(main_row)
    view_frame.pack(side="left", fill="both", expand=True)

    info_label = theme.Label(
        sidebar,
        text="No model loaded.\nDrag & drop an STL/OBJ/PLY,\nor use Open Model.",
        muted=True, justify="center",
    )
    info_label.pack(fill="x", padx=10, pady=(14, 10))

    history_row = theme.Frame(sidebar)
    history_row.pack(fill="x", padx=10, pady=(0, 8))
    btn_undo = theme.Button(history_row, "\u21a9 Undo", command=lambda: undo())
    btn_undo.pack(side="left", expand=True, fill="x", padx=(0, 3))
    btn_redo = theme.Button(history_row, "\u21aa Redo", command=lambda: redo())
    btn_redo.pack(side="left", expand=True, fill="x", padx=(3, 0))

    btn_open = theme.Button(sidebar, "\U0001F4C2 Open Model", command=lambda: open_file())
    btn_open.pack(fill="x", padx=10, pady=4)

    btn_save = theme.Button(sidebar, "\U0001F4BE Export / Save As", command=lambda: save_file())
    btn_save.pack(fill="x", padx=10, pady=4)

    btn_clear = theme.Button(sidebar, "Clear", command=lambda: clear_model())
    btn_clear.pack(fill="x", padx=10, pady=4)

    aio_djinn.send_button(sidebar, lambda: files_to_send()).pack(fill="x", padx=10, pady=4)

    btn_stop = theme.Button(sidebar, "Stop", command=lambda: stop_job(), kind="danger", state="disabled")
    btn_stop.pack(fill="x", padx=10, pady=4)

    btn_cut_tool = theme.Button(sidebar, "\U0001F52A Plane Cut", kind="info", command=lambda: start_plane_cut())
    btn_cut_tool.pack(fill="x", padx=10, pady=(16, 4))

    tool_panel = theme.Panel(sidebar)
    theme.Label(
        tool_panel,
        text="Plane Cut\nDrag in the view to position\n& orient the cut plane.",
        muted=True, justify="left",
    ).pack(anchor="w", padx=8, pady=(8, 6))

    # Optional Meshmixer-style cap/fill for the cut surface.  When enabled,
    # the preview is hole-filled after clipping so the result is a closed
    # solid instead of an open shell.
    cap_cut_var = tk.BooleanVar(value=False)
    theme.Checkbutton(
        tool_panel,
        text="Fill / Cap cut (make solid)",
        variable=cap_cut_var,
        command=lambda: update_cut_preview(),
    ).pack(anchor="w", padx=8, pady=(0, 7))

    tool_btn_row = theme.Frame(tool_panel)
    tool_btn_row.pack(fill="x", padx=8, pady=(0, 8))
    btn_accept = theme.Button(tool_btn_row, "Accept", kind="primary", command=lambda: accept_cut())
    btn_accept.pack(side="left", expand=True, fill="x", padx=(0, 3))
    btn_cancel = theme.Button(tool_btn_row, "Cancel", kind="danger", command=lambda: cancel_cut())
    btn_cancel.pack(side="left", expand=True, fill="x", padx=(3, 0))
    # tool_panel is packed/unpacked on demand by start_plane_cut/close_tool.

    status = theme.Label(sidebar, text="", muted=True, wraplength=210, justify="left")
    status.pack(fill="x", padx=10, pady=(16, 10), side="bottom")

    view_label = theme.Label(view_frame, bg="#0d0d0d")
    view_label.pack(fill="both", expand=True)

    # Meshmixer-style rotation snapping/readout for Plane Cut.
    rotation_snap_deg = 5.0
    rotation_readout = theme.Label(
        view_frame, text="", bg="#0d0d0d", fg=theme.FG,
        padx=16, pady=8, justify="center",
        font=(theme.FONT_FAMILY, 20, "bold"),
    )
    rotation_readout.place(relx=0.5, rely=0.08, anchor="n")
    rotation_readout.place_forget()

    # ------------------------------------------------------------------
    # VTK pipeline (off-screen render window, no on-screen native window)
    # ------------------------------------------------------------------
    renderer = vtkRenderer()
    renderer.SetBackground(*_hex_to_rgb01("#1a1a1a"))
    renderer.SetBackground2(*_hex_to_rgb01("#2e2e2e"))
    renderer.GradientBackgroundOn()

    render_window = vtkRenderWindow()
    render_window.SetOffScreenRendering(1)
    render_window.AddRenderer(renderer)
    render_window.SetSize(800, 700)

    iren = vtkGenericRenderWindowInteractor()
    iren.SetRenderWindow(render_window)
    render_window.SetInteractor(iren)
    # vtkInteractorStyleTerrain was tried first but its OnMouseWheelForward/
    # Backward are no-ops -- it never dollies the camera on wheel events no
    # matter how they're fed in, which is why zoom didn't work. Trackball
    # camera style supplies pan and wheel/right-drag zoom. Plain left
    # orbit is handled separately to avoid trackball roll and flipping.
    iren.SetInteractorStyle(vtkInteractorStyleTrackballCamera())
    iren.EnableRenderOff()  # we drive rendering ourselves, throttled below
    iren.Initialize()

    actor = vtkActor()
    mapper = vtkPolyDataMapper()
    actor.SetMapper(mapper)
    # Render the loaded model as a visible solid mesh. The previous black
    # wireframe was effectively invisible against the dark viewport.
    # Meshmixer-style solid display: smooth shaded surface, no wireframe edges.
    actor.GetProperty().SetColor(0.78, 0.78, 0.80)
    actor.GetProperty().SetRepresentationToSurface()
    actor.GetProperty().SetEdgeVisibility(False)
    actor.GetProperty().SetLighting(True)
    actor.GetProperty().SetInterpolationToPhong()
    actor.GetProperty().SetAmbient(0.22)
    actor.GetProperty().SetDiffuse(0.78)
    actor.GetProperty().SetSpecular(0.12)
    actor.GetProperty().SetSpecularPower(24.0)
    actor.VisibilityOff()
    renderer.AddActor(actor)

    preview_actor = vtkActor()
    preview_mapper = vtkPolyDataMapper()
    preview_actor.SetMapper(preview_mapper)
    preview_actor.GetProperty().SetColor(0.72, 0.72, 0.75)
    preview_actor.GetProperty().SetRepresentationToSurface()
    preview_actor.GetProperty().SetEdgeVisibility(False)
    preview_actor.GetProperty().SetLighting(True)
    preview_actor.GetProperty().SetInterpolationToPhong()
    preview_actor.GetProperty().SetAmbient(0.22)
    preview_actor.GetProperty().SetDiffuse(0.78)
    preview_actor.GetProperty().SetSpecular(0.10)
    preview_actor.GetProperty().SetSpecularPower(24.0)
    preview_actor.VisibilityOff()
    renderer.AddActor(preview_actor)

    # ------------------------------------------------------------------
    # Meshmixer-style transform gizmo
    # ------------------------------------------------------------------
    # PyMixer does not have a native VTK transform widget that matches the
    # combined Meshmixer look, so the gizmo is built from ordinary VTK
    # actors.  Each handle is pickable, and its drag math is handled below
    # before camera events are sent to vtkInteractorStyleTrackballCamera.
    #
    # X = red, Y = green, Z = blue, matching the Meshmixer convention.
    # There are translation arrows, rotation rings, axis scale cubes and a
    # center cube for uniform scaling.  The gizmo is screen-sized so it stays
    # comfortably usable while the camera is zoomed in/out.
    gizmo = {
        "actors": {},
        "origin": np.array((0.0, 0.0, 0.0), dtype=float),
        "visible": False,
        "scale": 1.0,
        "radius_px": 92.0,
        "colors": {
            "x": (0.86, 0.20, 0.20),
            "y": (0.25, 0.78, 0.30),
            "z": (0.25, 0.45, 0.90),
            "outer": (0.70, 0.70, 0.70),
            "center": (0.82, 0.82, 0.82),
        },
        "sources": {},
        "hit_actors": {},
        "handle_by_actor": {},
        # Local gizmo frame. Columns are the gizmo X/Y/Z axes in world space.
        "basis": np.eye(3, dtype=float),
    }
    state["gizmo"] = gizmo

    def _gizmo_actor(name, source, color, opacity=1.0):
        mapper_ = vtkPolyDataMapper()
        mapper_.SetInputConnection(source.GetOutputPort())
        actor_ = vtkActor()
        actor_.SetMapper(mapper_)
        actor_.GetProperty().SetColor(*color)
        actor_.GetProperty().SetOpacity(opacity)
        actor_.GetProperty().SetAmbient(0.75)
        actor_.GetProperty().SetDiffuse(0.25)
        actor_.PickableOn()
        actor_.VisibilityOff()
        renderer.AddActor(actor_)
        gizmo["actors"][name] = actor_
        return actor_

    # Translation arrows: the stock vtkArrowSource points +X.
    # Use one shared model-space length for all three colored axes so the
    # red/green/blue handles always reach the same distance from the center.
    axis_arrow_length = 1.55
    for axis, color in (("x", gizmo["colors"]["x"]), ("y", gizmo["colors"]["y"]), ("z", gizmo["colors"]["z"])):
        src = vtkArrowSource()
        src.SetShaftResolution(16)
        src.SetTipResolution(20)
        src.SetTipLength(0.22)
        src.SetTipRadius(0.075)
        src.SetShaftRadius(0.025)
        gizmo["sources"][f"arrow_{axis}"] = src
        a = _gizmo_actor(f"translate_{axis}", src, color)

    # Plane-position arrows: four arrows lying in the cutting plane.
    # They provide explicit left/right and up/down movement of the plane.
    # A pair shares one drag handle, so dragging either direction moves
    # continuously along that plane-local axis.
    for name, color in (("u", gizmo["colors"]["x"]), ("v", gizmo["colors"]["y"])):
        src = vtkArrowSource()
        src.SetShaftResolution(16)
        src.SetTipResolution(20)
        src.SetTipLength(0.18)
        src.SetTipRadius(0.07)
        src.SetShaftRadius(0.023)
        gizmo["sources"][f"plane_move_{name}_pos"] = src
        gizmo["sources"][f"plane_move_{name}_neg"] = src
        _gizmo_actor(f"plane_move_{name}_pos", src, color)
        _gizmo_actor(f"plane_move_{name}_neg", src, color)

    # Rotation rings: thin tori, one around each axis.
    for axis, color in (("x", gizmo["colors"]["x"]), ("y", gizmo["colors"]["y"]), ("z", gizmo["colors"]["z"])):
        torus = vtkParametricTorus()
        torus.SetRingRadius(0.83)
        torus.SetCrossSectionRadius(0.026)
        src = vtkParametricFunctionSource()
        src.SetUResolution(96)
        src.SetVResolution(10)
        src.SetParametricFunction(torus)
        src.Update()
        gizmo["sources"][f"ring_{axis}"] = src
        a = _gizmo_actor(f"rotate_{axis}", src, color, 0.95)
        # vtkParametricTorus lies in the XY plane, with its normal on Z.

    # Small scale handles at the end of each axis.
    for axis, color in (("x", gizmo["colors"]["x"]), ("y", gizmo["colors"]["y"]), ("z", gizmo["colors"]["z"])):
        src = vtkCubeSource()
        src.SetXLength(0.115)
        src.SetYLength(0.115)
        src.SetZLength(0.115)
        src.Update()
        gizmo["sources"][f"scale_{axis}"] = src
        _gizmo_actor(f"scale_{axis}", src, color)

    center_src = vtkCubeSource()
    center_src.SetXLength(0.16)
    center_src.SetYLength(0.16)
    center_src.SetZLength(0.16)
    center_src.Update()
    gizmo["sources"]["scale_uniform"] = center_src
    _gizmo_actor("scale_uniform", center_src, gizmo["colors"]["center"])

    # A faint outer ring gives the combined rotate/trackball silhouette seen
    # in Meshmixer without interfering with the colored axis rings.
    outer_torus = vtkParametricTorus()
    outer_torus.SetRingRadius(1.08)
    outer_torus.SetCrossSectionRadius(0.010)
    outer_src = vtkParametricFunctionSource()
    outer_src.SetUResolution(96)
    outer_src.SetVResolution(6)
    outer_src.SetParametricFunction(outer_torus)
    outer_src.Update()
    outer_actor = _gizmo_actor("trackball", outer_src, gizmo["colors"]["outer"], 0.45)
    gizmo["actors"]["trackball"].PickableOff()

    # Invisible, enlarged hit targets make the gizmo much easier to grab
    # without changing its Meshmixer-style visual size.  The visible handles
    # stay the same; these proxy actors are only for picking.
    def _gizmo_hit_actor(name, source, handle, opacity=0.0):
        mapper_ = vtkPolyDataMapper()
        mapper_.SetInputConnection(source.GetOutputPort())
        hit = vtkActor()
        hit.SetMapper(mapper_)
        hit.GetProperty().SetOpacity(opacity)
        hit.GetProperty().SetAmbient(1.0)
        hit.GetProperty().SetDiffuse(0.0)
        hit.PickableOn()
        renderer.AddActor(hit)
        gizmo["hit_actors"][name] = hit
        gizmo["handle_by_actor"][hit] = handle
        hit.VisibilityOff()
        return hit

    def _axis_vec(axis, basis=None):
        if basis is None:
            basis = gizmo.get("basis", np.eye(3, dtype=float))
        idx = {"x": 0, "y": 1, "z": 2}[axis]
        return np.asarray(basis[:, idx], dtype=float)

    def _plane_move_vec(axis, basis=None):
        """Return the two in-plane movement directions used by Plane Cut arrows."""
        if basis is None:
            basis = gizmo.get("basis", np.eye(3, dtype=float))
        if axis == "u":
            return np.asarray(basis[:, 0], dtype=float)
        if axis == "v":
            return np.asarray(basis[:, 1], dtype=float)
        return _axis_vec(axis, basis)

    def _make_rotation3(axis_vec, angle):
        return _rotation_matrix(np.asarray(axis_vec, dtype=float), angle)

    def _set_actor_orientation_from_matrix(actor, matrix):
        t = vtkTransform()
        t.SetMatrix([
            float(matrix[0,0]), float(matrix[0,1]), float(matrix[0,2]), 0.0,
            float(matrix[1,0]), float(matrix[1,1]), float(matrix[1,2]), 0.0,
            float(matrix[2,0]), float(matrix[2,1]), float(matrix[2,2]), 0.0,
            0.0, 0.0, 0.0, 1.0,
        ])
        actor.SetOrientation(*t.GetOrientation())

    def _base_axis_rotation(axis):
        if axis == "x":
            return np.array(((1.,0.,0.),(0.,1.,0.),(0.,0.,1.)))
        if axis == "y":
            # Shared legacy frame for the visual rings/hit helpers.
            return np.array(((0.,-1.,0.),(1.,0.,0.),(0.,0.,1.)))
        return np.array(((0.,0.,1.),(0.,1.,0.),(-1.,0.,0.)))

    def _base_translation_rotation(axis):
        # vtkArrowSource points along its local +X axis.  For the visible
        # translation arrows we want +X -> the actual world/gizmo axis.
        if axis == "x":
            return np.array(((1.,0.,0.),(0.,1.,0.),(0.,0.,1.)))
        if axis == "y":
            return np.array(((0.,-1.,0.),(1.,0.,0.),(0.,0.,1.)))
        # Blue/Z must point upward in our front view (+Z), not downward.
        return np.array(((0.,0.,1.),(0.,1.,0.),(-1.,0.,0.)))

    # Axis hit targets: about 4x the visible shaft thickness, plus the arrow tip.
    # This makes the red/green/blue handles easy to grab even when the camera
    # is at an angle or the model is detailed.
    for axis in ("x", "y", "z"):
        hit_src = vtkCylinderSource()
        hit_src.SetResolution(16)
        hit_src.SetRadius(0.14)
        hit_src.SetHeight(axis_arrow_length)
        hit_src.SetCenter(0.5 * axis_arrow_length * _axis_vec(axis)[0], 0.5 * axis_arrow_length * _axis_vec(axis)[1], 0.5 * axis_arrow_length * _axis_vec(axis)[2])
        hit_src.Update()
        # vtkCylinderSource is along Z; rotate its local Z axis to the target axis.
        hit = _gizmo_hit_actor(f"translate_hit_{axis}", hit_src, f"translate_{axis}")

        ring_torus = vtkParametricTorus()
        ring_torus.SetRingRadius(0.83)
        ring_torus.SetCrossSectionRadius(0.085)
        ring_src = vtkParametricFunctionSource()
        ring_src.SetUResolution(96)
        ring_src.SetVResolution(14)
        ring_src.SetParametricFunction(ring_torus)
        ring_src.Update()
        ring_hit = _gizmo_hit_actor(f"rotate_hit_{axis}", ring_src, f"rotate_{axis}")
        if axis == "x":
            ring_hit.RotateY(90)
        elif axis == "y":
            ring_hit.RotateX(90)

    # Larger center and scale-box hit targets.
    center_hit_src = vtkCubeSource()
    center_hit_src.SetXLength(0.28)
    center_hit_src.SetYLength(0.28)
    center_hit_src.SetZLength(0.28)
    center_hit_src.Update()
    _gizmo_hit_actor("scale_hit_uniform", center_hit_src, "scale_uniform")

    for axis in ("x", "y", "z"):
        cube_hit_src = vtkCubeSource()
        cube_hit_src.SetXLength(0.22)
        cube_hit_src.SetYLength(0.22)
        cube_hit_src.SetZLength(0.22)
        cube_hit_src.SetCenter(0, 0, 0)
        cube_hit_src.Update()
        _gizmo_hit_actor(f"scale_hit_{axis}", cube_hit_src, f"scale_{axis}")

    # Handle lookup used by the mouse-picking code.
    handle_by_actor = {}
    for key, act in gizmo["actors"].items():
        handle_by_actor[act] = key
    # Add the enlarged invisible hit targets.
    for key, act in gizmo["hit_actors"].items():
        # _gizmo_hit_actor already records the intended handle.
        handle_by_actor[act] = gizmo["handle_by_actor"].get(act, key.replace("_hit", ""))
    gizmo["handle_by_actor"] = handle_by_actor

    w2i = vtkWindowToImageFilter()
    w2i.SetInput(render_window)
    w2i.ReadFrontBufferOff()  # off-screen windows have no displayed front buffer

    # ------------------------------------------------------------------
    # Render -> numpy -> PhotoImage, driven by a fixed-cadence timer
    # ------------------------------------------------------------------
    # Previously this was throttled with root.after_idle(), which sounds
    # right but isn't: during a fast mouse drag, Tk keeps finding queued
    # <Motion> events to service and never actually reaches "idle", so
    # do_render() gets starved and the view only catches up once you stop
    # moving the mouse -- which is exactly the laggy/late rotation this
    # was causing. A plain timer tick fires on a fixed wall-clock cadence
    # regardless of what's sitting in the event queue, so it isn't starved
    # by a burst of motion events.
    #
    # Each frame was also allocating a brand-new ImageTk.PhotoImage, which
    # adds real overhead on top of that. Now the same PhotoImage buffer is
    # reused via .paste() every frame, and only reallocated when the pixel
    # dimensions actually change.
    state["photo_size"] = None

    def do_render():
        state["render_pending"] = False
        if not state["alive"]:
            return
        w = max(view_label.winfo_width(), 50)
        h = max(view_label.winfo_height(), 50)
        if (w, h) != state["size"]:
            render_window.SetSize(w, h)
            state["size"] = (w, h)
        render_window.Render()
        w2i.Modified()
        w2i.Update()
        img = w2i.GetOutput()
        dims = img.GetDimensions()
        arr = vtk_to_numpy(img.GetPointData().GetScalars())
        arr = arr.reshape(dims[1], dims[0], -1)
        arr = np.flipud(arr)  # VTK images are bottom-up
        pil_img = Image.fromarray(arr)

        photo = state["photo"]
        if photo is None or state["photo_size"] != (dims[0], dims[1]):
            # Size changed (or first frame) -- PhotoImage can't be resized
            # in place, so allocate a new one and rebind the label to it.
            photo = ImageTk.PhotoImage(pil_img)
            state["photo"] = photo
            state["photo_size"] = (dims[0], dims[1])
            view_label.config(image=photo)
        else:
            # Same size as last frame: update the existing buffer in
            # place instead of creating a new Tk image object every frame.
            photo.paste(pil_img)

    def render_tick():
        if not state["alive"]:
            return
        if state["render_pending"]:
            do_render()
        # Recompute the gizmo's world scale after camera/viewport changes so
        # it keeps the same usable screen size while orbiting and zooming.
        try:
            _update_gizmo_transform()
        except Exception:
            pass
        state["render_after_id"] = root.after(16, render_tick)  # ~60fps

    def request_render():
        state["render_pending"] = True

    # Start the render loop; it runs for the tool's lifetime and is
    # cancelled in cleanup() below.
    state["render_after_id"] = root.after(16, render_tick)

    # ------------------------------------------------------------------
    # Gizmo math + mouse/keyboard -> VTK interactor events
    # ------------------------------------------------------------------
    picker = vtkPropPicker()

    def _world_ray(display_x, display_y):
        # Return the world-space ray passing through a screen pixel.
        renderer.SetDisplayPoint(float(display_x), float(display_y), 0.0)
        renderer.DisplayToWorld()
        p0 = np.array(renderer.GetWorldPoint()[:3], dtype=float)
        renderer.SetDisplayPoint(float(display_x), float(display_y), 1.0)
        renderer.DisplayToWorld()
        p1 = np.array(renderer.GetWorldPoint()[:3], dtype=float)
        d = p1 - p0
        n = np.linalg.norm(d)
        if n < 1e-12:
            return p0, np.array((0.0, 0.0, 1.0), dtype=float)
        return p0, d / n

    def _closest_axis_parameter(ray_origin, ray_dir, axis_origin, axis_dir):
        # Parameter t on axis_origin + t*axis_dir at the point closest to
        # the mouse ray. This gives clean one-axis translation.
        v = axis_dir / max(np.linalg.norm(axis_dir), 1e-12)
        w = ray_origin - axis_origin
        b = float(np.dot(ray_dir, v))
        d = float(np.dot(ray_dir, w))
        e = float(np.dot(v, w))
        denom = 1.0 - b * b
        if abs(denom) < 1e-8:
            # The ray is nearly parallel to the movement axis.  There is no
            # unique closest point, so keep the current scalar instead of
            # introducing a large numerical jump.
            return e
        # Correct closest-point parameter for the axis.  The old expression
        # had the sign reversed, which made every translation handle move in
        # the opposite direction from the mouse.
        return (e - b * d) / denom

    def _ray_plane_hit(display_x, display_y, plane_origin, plane_normal):
        ro, rd = _world_ray(display_x, display_y)
        n = plane_normal / max(np.linalg.norm(plane_normal), 1e-12)
        denom = float(np.dot(rd, n))
        if abs(denom) < 1e-8:
            return None
        t = float(np.dot(plane_origin - ro, n) / denom)
        return ro + rd * t

    def _rotation_matrix(axis, angle):
        axis = axis / max(np.linalg.norm(axis), 1e-12)
        x, y, z = axis
        c = np.cos(angle)
        s = np.sin(angle)
        C = 1.0 - c
        return np.array([
            [x*x*C+c,   x*y*C-z*s, x*z*C+y*s],
            [y*x*C+z*s, y*y*C+c,   y*z*C-x*s],
            [z*x*C-y*s, z*y*C+x*s, z*z*C+c],
        ])

    def _camera_world_per_pixel(origin):
        cam = renderer.GetActiveCamera()
        width, height = render_window.GetSize()
        height = max(int(height), 1)
        if cam.GetParallelProjection():
            world_height = max(cam.GetParallelScale() * 2.0, 1e-9)
        else:
            pos = np.array(cam.GetPosition(), dtype=float)
            d = max(float(np.linalg.norm(pos - origin)), 1e-9)
            world_height = 2.0 * d * np.tan(np.deg2rad(cam.GetViewAngle()) * 0.5)
        return world_height / height

    def _update_gizmo_transform():
        mesh = state.get("mesh")
        g = state.get("gizmo")
        if mesh is None or g is None:
            if g is not None:
                for a in g["actors"].values():
                    a.VisibilityOff()
                g["visible"] = False
            return

        # The transform gizmo is a Plane Cut control only. It should not
        # appear around ordinary loaded models.
        if not state.get("cutting"):
            for a in g["actors"].values():
                a.VisibilityOff()
            for a in g["hit_actors"].values():
                a.VisibilityOff()
            g["visible"] = False
            return

        origin = np.array(state.get("plane_origin", g["origin"]), dtype=float)
        g["origin"] = origin.copy()
        # Keep the gizmo visually around 90 px in radius regardless of zoom.
        px_world = _camera_world_per_pixel(origin)
        scale = max(px_world * g["radius_px"], 1e-6)
        g["scale"] = scale

        for key, a in g["actors"].items():
            a.VisibilityOn()
            if key == "trackball":
                a.SetPosition(*origin)
                a.SetScale(scale)
                continue
            if key.startswith("plane_move_"):
                a.SetPosition(*origin)
                a.SetScale(scale * 0.98)
                parts = key.split("_")
                axis = parts[2]
                sign = 1.0 if parts[3] == "pos" else -1.0
                # Arrow local +X is aligned to the requested plane-local basis.
                bv = _plane_move_vec(axis, gizmo["basis"])
                M = np.eye(3, dtype=float)
                # Build a frame whose local +X follows the plane direction and
                # local +Z follows the plane normal.
                n = np.asarray(gizmo["basis"][:,2], dtype=float)
                u = np.asarray(bv * sign, dtype=float)
                vv = _normalize(np.cross(n, u))
                n2 = _normalize(np.cross(u, vv))
                M = np.column_stack((u, vv, n2))
                _set_actor_orientation_from_matrix(a, M)
                continue
            if key.startswith("translate_") or key.startswith("rotate_"):
                a.SetPosition(*origin)
                a.SetScale(scale)
                if key.startswith("translate_"):
                    axis = key.split("_")[-1]
                    _set_actor_orientation_from_matrix(a, gizmo["basis"] @ _base_translation_rotation(axis))
                    a.SetScale(scale)
                elif key.startswith("rotate_"):
                    axis = key.split("_")[-1]
                    # Torus local normal is +Z; the base matrices below map it
                    # onto X/Y/Z before applying the gizmo's current local frame.
                    _set_actor_orientation_from_matrix(a, gizmo["basis"] @ _base_axis_rotation(axis))
                continue
            if key.startswith("scale_"):
                axis = key.split("_")[-1]
                if axis == "uniform":
                    a.SetPosition(*origin)
                else:
                    a.SetPosition(*(origin + _axis_vec(axis) * (scale * 0.92)))
                a.SetScale(scale)

        # Keep the enlarged hit proxies hidden. Picking is done in screen space
        # so these helper meshes cannot occlude or otherwise affect the model.
        for key, a in g["hit_actors"].items():
            a.VisibilityOff()
            if key.startswith("translate_hit_") or key.startswith("rotate_hit_"):
                a.SetPosition(*origin)
                a.SetScale(scale)
                axis = key.rsplit("_", 1)[-1]
                _set_actor_orientation_from_matrix(a, gizmo["basis"] @ _base_translation_rotation(axis))
                a.SetScale(scale)
            elif key == "scale_hit_uniform":
                a.SetPosition(*origin)
                a.SetScale(scale)
            elif key.startswith("scale_hit_"):
                axis = key.split("_")[-1]
                a.SetPosition(*(origin + _axis_vec(axis) * (scale * 0.92)))
                a.SetScale(scale)

        # Keep the gizmo visible over the solid-shaded model.
        g["visible"] = True

    def _world_to_display(point):
        renderer.SetWorldPoint(float(point[0]), float(point[1]), float(point[2]), 1.0)
        renderer.WorldToDisplay()
        return np.array(renderer.GetDisplayPoint()[:2], dtype=float)

    def _point_segment_distance_2d(p, a, b):
        ab = b - a
        denom = float(np.dot(ab, ab))
        if denom < 1e-12:
            return float(np.linalg.norm(p - a))
        t = float(np.clip(np.dot(p - a, ab) / denom, 0.0, 1.0))
        return float(np.linalg.norm(p - (a + t * ab)))

    def _rotation_plane_basis(axis):
        """Return stable world-space basis vectors for the plane normal to an axis."""
        if axis == "x":
            return np.array((0.0, 1.0, 0.0), dtype=float), np.array((0.0, 0.0, 1.0), dtype=float)
        if axis == "y":
            return np.array((1.0, 0.0, 0.0), dtype=float), np.array((0.0, 0.0, 1.0), dtype=float)
        return np.array((1.0, 0.0, 0.0), dtype=float), np.array((0.0, 1.0, 0.0), dtype=float)

    def _rotation_plane_hit(display_x, display_y, origin, axis):
        """Intersect the mouse ray with the plane through origin, normal to axis."""
        ro, rd = _world_ray(display_x, display_y)
        av = _axis_vec(axis) if isinstance(axis, str) else _normalize(np.asarray(axis, dtype=float))
        denom = float(np.dot(rd, av))
        if abs(denom) < 1e-7:
            return None
        t = float(np.dot(origin - ro, av) / denom)
        hit = ro + rd * t
        v = hit - origin
        radial = v - av * float(np.dot(v, av))
        if float(np.linalg.norm(radial)) < 1e-8:
            return None
        return hit

    def _rotation_angle_between(axis, start_vec, current_vec):
        """Signed angle from start_vec to current_vec around the selected axis."""
        av = _axis_vec(axis) if isinstance(axis, str) else _normalize(np.asarray(axis, dtype=float))
        a = np.asarray(start_vec, dtype=float)
        b = np.asarray(current_vec, dtype=float)
        a -= av * float(np.dot(a, av))
        b -= av * float(np.dot(b, av))
        na = float(np.linalg.norm(a))
        nb = float(np.linalg.norm(b))
        if na < 1e-8 or nb < 1e-8:
            return None
        a /= na
        b /= nb
        sin_term = float(np.dot(av, np.cross(a, b)))
        cos_term = float(np.clip(np.dot(a, b), -1.0, 1.0))
        return float(np.arctan2(sin_term, cos_term))

    def _rotation_screen_fallback(axis, origin, start_mouse, current_mouse):
        """Fallback used only when the 3D rotation plane is edge-on to the camera."""
        center = _world_to_display(origin)
        u, v = _rotation_plane_basis(axis)
        pu = _world_to_display(origin + u) - center
        pv = _world_to_display(origin + v) - center
        p = np.asarray(start_mouse, dtype=float) - center
        q = np.asarray(current_mouse, dtype=float) - center

        A = np.array(((float(pu[0]), float(pv[0])), (float(pu[1]), float(pv[1]))), dtype=float)
        det = float(np.linalg.det(A))
        if abs(det) < 1e-8:
            # When the selected ring is edge-on, use the visible screen
            # tangent around the gizmo center.
            if float(np.linalg.norm(p)) < 1e-8 or float(np.linalg.norm(q)) < 1e-8:
                return 0.0
            raw = float(np.arctan2(q[1], q[0]) - np.arctan2(p[1], p[0]))
            while raw > np.pi:
                raw -= 2.0 * np.pi
            while raw < -np.pi:
                raw += 2.0 * np.pi
            return raw

        pcoef = np.linalg.solve(A, p)
        qcoef = np.linalg.solve(A, q)
        if float(np.linalg.norm(pcoef)) < 1e-8 or float(np.linalg.norm(qcoef)) < 1e-8:
            return 0.0
        pcoef /= float(np.linalg.norm(pcoef))
        qcoef /= float(np.linalg.norm(qcoef))
        raw = float(np.arctan2(qcoef[1], qcoef[0]) - np.arctan2(pcoef[1], pcoef[0]))
        while raw > np.pi:
            raw -= 2.0 * np.pi
        while raw < -np.pi:
            raw += 2.0 * np.pi
        return raw

    def _pick_gizmo_handle(x, y):
        g = state.get("gizmo")
        if g is None or not g.get("visible"):
            return None

        # VTK display coordinates have their origin at the bottom-left; Tk
        # mouse coordinates have their origin at the top-left.
        _, rh = render_window.GetSize()
        mouse = np.array((float(x), float(rh - y)), dtype=float)
        origin = np.asarray(g["origin"], dtype=float)
        scale = float(max(g.get("scale", 1.0), 1e-9))
        origin2 = _world_to_display(origin)

        # Center uniform-scale handle gets first priority.
        if float(np.linalg.norm(mouse - origin2)) <= 12.0:
            return "scale_uniform"

        # Rotation rings take priority over all translation arrows.  The old
        # picker allowed the large arrow corridors to steal portions of the
        # ring circumference, which made some sections of a ring impossible
        # to grab.  Test the full projected circumference first.
        ring_hits = []
        b = np.asarray(gizmo["basis"], dtype=float)
        ring_basis = {
            "x": (b[:,1], b[:,2]),
            "y": (b[:,0], b[:,2]),
            "z": (b[:,0], b[:,1]),
        }
        for axis in ("x", "y", "z"):
            u, v = ring_basis[axis]
            best = float("inf")
            # Dense enough to follow the actual projected torus without
            # leaving dead spots between samples.
            for i in range(721):
                a = (2.0 * np.pi * i) / 720.0
                wp = origin + scale * 0.83 * (np.cos(a) * u + np.sin(a) * v)
                q = _world_to_display(wp)
                d = float(np.linalg.norm(mouse - q))
                if d < best:
                    best = d
            ring_hits.append((best, f"rotate_{axis}"))

        ring_d, ring_handle = min(ring_hits, key=lambda item: item[0])
        if ring_d <= 34.0:
            return ring_handle

        # Dedicated plane-position arrows.  These are intentionally tested
        # after the rings so the movement handles cannot steal the ring click.
        plane_candidates = []
        for axis in ("u", "v"):
            av = _plane_move_vec(axis, gizmo["basis"])
            tip = _world_to_display(origin + av * (scale * 1.50))
            tip_neg = _world_to_display(origin - av * (scale * 1.50))
            dpos = _point_segment_distance_2d(mouse, origin2, tip)
            dneg = _point_segment_distance_2d(mouse, origin2, tip_neg)
            plane_candidates.append((min(dpos, dneg), f"plane_move_{axis}"))
        pd, ph = min(plane_candidates, key=lambda item: item[0])
        if pd <= 28.0:
            axis = ph.rsplit("_", 1)[-1]
            av = _plane_move_vec(axis, gizmo["basis"])
            tip_pos = _world_to_display(origin + av * (scale * 1.50))
            tip_neg = _world_to_display(origin - av * (scale * 1.50))
            if float(np.linalg.norm(mouse - tip_pos)) <= float(np.linalg.norm(mouse - tip_neg)):
                return f"plane_move_{axis}_pos"
            return f"plane_move_{axis}_neg"

        # Translation and axis-scale handles.  Keep these narrower so they do
        # not overlap most of the rotation rings.
        candidates = []
        for axis in ("x", "y", "z"):
            av = _axis_vec(axis)
            arrow_len = scale * 1.55
            tip = _world_to_display(origin + av * arrow_len)
            d = _point_segment_distance_2d(mouse, origin2, tip)
            hit_radius = 30.0
            candidates.append((d, f"translate_{axis}", hit_radius))
            cube = _world_to_display(origin + av * (scale * 0.92))
            dc = float(np.linalg.norm(mouse - cube))
            candidates.append((dc, f"scale_{axis}", 24.0))

        # Otherwise fall back to the translation/scale handles.
        d, handle, hit_radius = min(candidates, key=lambda item: item[0])
        if d <= hit_radius:
            return handle

        return handle if d <= hit_radius else None

    def _begin_gizmo_drag(handle, event):
        g = state["gizmo"]
        origin = np.array(g["origin"], dtype=float)
        drag = {
            "handle": handle,
            "start_xy": (event.x, event.y),
            "origin": origin.copy(),
            "base_mesh": state["mesh"].copy(),
            "changed": False,
            "start_scale": 1.0,
            "basis0": np.asarray(gizmo.get("basis", np.eye(3)), dtype=float).copy(),
        }
        h = max(int(render_window.GetSize()[1]), 1)
        display_y = h - event.y

        if handle.startswith("plane_move_"):
            # Handle names are plane_move_<u|v>_<pos|neg>.  The final
            # component is the arrow direction, not the movement axis.
            parts = handle.split("_")
            axis = parts[2]
            sign = 1.0 if parts[3] == "pos" else -1.0
            av = (_plane_move_vec(axis, gizmo["basis"]) * sign).copy()
            drag["axis_vec"] = av
            drag["axis"] = axis
            ro, rd = _world_ray(event.x, display_y)
            drag["t0"] = _closest_axis_parameter(ro, rd, origin, av)
            if state.get("cutting"):
                drag["plane_origin0"] = np.array(state["plane_origin"], dtype=float)

        elif handle.startswith("translate_"):
            axis = handle[-1]
            av = _axis_vec(axis).copy()
            drag["axis_vec"] = av
            ro, rd = _world_ray(event.x, display_y)
            drag["axis"] = axis
            drag["t0"] = _closest_axis_parameter(ro, rd, origin, av)
            if state.get("cutting"):
                drag["plane_origin0"] = np.array(state["plane_origin"], dtype=float)
                drag["plane_normal0"] = np.array(state["plane_normal"], dtype=float)

        elif handle.startswith("rotate_"):
            axis = handle[-1]
            axis_vec = _axis_vec(axis).copy()
            drag["axis"] = axis
            drag["axis_vec"] = axis_vec
            start_mouse = np.array((float(event.x), float(display_y)), dtype=float)
            drag["rotation_start_mouse_display"] = start_mouse
            drag["rotation_prev_mouse_display"] = start_mouse.copy()
            drag["rotation_angle"] = 0.0
            drag["rotation_snapped_angle"] = 0.0
            drag["basis"] = np.asarray(gizmo.get("basis", np.eye(3)), dtype=float).copy()
            _update_rotation_readout(0.0)
            drag["scale"] = float(gizmo.get("scale", 1.0))
            start_ring_angle, _, _ = _projected_ring_angle(drag, start_mouse)
            drag["rotation_prev_ring_angle"] = start_ring_angle

            # Keep the nearest visible ring point information for legacy state/debugging.
            if state.get("cutting"):
                drag["plane_origin0"] = np.array(state["plane_origin"], dtype=float)
                drag["plane_normal0"] = np.array(state["plane_normal"], dtype=float)

        elif handle.startswith("scale_"):
            axis = handle.split("_")[-1]
            drag["axis"] = axis
            if state.get("cutting"):
                drag["plane_size0"] = float(state.get("plane_size", 1.0))
        else:
            return False

        state["gizmo_drag"] = drag
        return True

    def _projected_ring_angle(drag, mouse_display):
        """Return the parametric angle on the projected ring nearest the mouse."""
        axis = drag["axis"]
        basis = np.asarray(drag["basis"], dtype=float)
        origin = np.asarray(drag["origin"], dtype=float)
        scale = float(drag["scale"])
        ring_basis = {
            "x": (basis[:,1], basis[:,2]),
            "y": (basis[:,0], basis[:,2]),
            "z": (basis[:,0], basis[:,1]),
        }
        u, v = ring_basis[axis]
        # Use a dense parametric search.  Importantly, we return the actual
        # ring parameter, not atan2(mouse-center), so perspective/ellipse
        # distortion does not change the rotation axis mapping.
        best_d = float("inf")
        best_angle = 0.0
        for i in range(1441):
            a = (2.0 * np.pi * i) / 1440.0
            wp = origin + scale * 0.83 * (np.cos(a) * u + np.sin(a) * v)
            q = _world_to_display(wp)
            d = float(np.linalg.norm(mouse_display - q))
            if d < best_d:
                best_d = d
                best_angle = a
        return best_angle, best_d, _world_to_display(origin)

    def _unwrap_angle_delta(new_angle, old_angle):
        d = float(new_angle - old_angle)
        while d > np.pi:
            d -= 2.0 * np.pi
        while d < -np.pi:
            d += 2.0 * np.pi
        return d

    def _rotation_drag_angle(drag, event):
        h = max(int(render_window.GetSize()[1]), 1)
        mouse_display = np.array((float(event.x), float(h - event.y)), dtype=float)
        angle, distance, _ = _projected_ring_angle(drag, mouse_display)
        if angle is not None and np.isfinite(angle):
            prev = drag.get("rotation_prev_ring_angle")
            if prev is not None:
                delta = _unwrap_angle_delta(angle, prev)
                # The dense ring search above keeps the selected point on the
                # same side of the projected circumference, so every mouse
                # event contributes to the accumulated rotation.  Do not
                # discard large-but-legitimate drags here; doing so created
                # dead sections where the ring would stop responding.
                drag["rotation_angle"] += delta
            drag["rotation_prev_ring_angle"] = angle
            drag["rotation_prev_mouse_display"] = mouse_display
        raw = float(drag.get("rotation_angle", 0.0))
        snapped = _snap_rotation_angle(raw)
        drag["rotation_snapped_angle"] = snapped
        _update_rotation_readout(snapped)
        return snapped

    def _snap_rotation_angle(angle):
        step = np.deg2rad(rotation_snap_deg)
        return float(np.round(float(angle) / step) * step) if step > 1e-12 else float(angle)

    def _update_rotation_readout(angle):
        # Keep the displayed snapped angle in the conventional [-180, 180)
        # range so a full turn never produces 365°, 370°, etc.
        deg = float(np.rad2deg(angle))
        deg = ((deg + 180.0) % 360.0) - 180.0
        if abs(deg) < 0.05:
            deg = 0.0
        elif abs(abs(deg) - 180.0) < 0.05:
            deg = 180.0
        rotation_readout.configure(text=f"{int(round(deg))}°")
        rotation_readout.place(relx=0.5, rely=0.08, anchor="n")

    def _hide_rotation_readout():
        rotation_readout.place_forget()

    def _apply_gizmo_drag(event):
        drag = state.get("gizmo_drag")
        if not drag:
            return False
        mesh = drag["base_mesh"].copy()
        origin = drag["origin"]
        handle = drag["handle"]

        if state.get("cutting"):
            if handle.startswith("plane_move_"):
                av = np.asarray(drag["axis_vec"], dtype=float)
                h = max(int(render_window.GetSize()[1]), 1)
                ro, rd = _world_ray(event.x, h - event.y)
                t = _closest_axis_parameter(ro, rd, origin, av)
                delta = av * (t - drag["t0"])
                state["plane_origin"] = np.asarray(drag["plane_origin0"], dtype=float) + delta
            elif handle.startswith("translate_"):
                axis = drag["axis"]
                av = _axis_vec(axis)
                h = max(int(render_window.GetSize()[1]), 1)
                ro, rd = _world_ray(event.x, h - event.y)
                t = _closest_axis_parameter(ro, rd, origin, av)
                delta = av * (t - drag["t0"])
                state["plane_origin"] = np.asarray(drag["plane_origin0"], dtype=float) + delta
            elif handle.startswith("rotate_"):
                av = np.asarray(drag["axis_vec"], dtype=float)
                angle = _rotation_drag_angle(drag, event)
                R = _rotation_matrix(av, angle)
                # Rotate the complete Plane Cut frame around the selected
                # local axis. The selected colored axis remains the pivot;
                # the other two gizmo axes and the cutting plane rotate with it.
                frame0 = np.asarray(drag.get("basis0", np.eye(3)), dtype=float)
                frame = R @ frame0
                # Re-orthonormalize to prevent numerical drift after many drags.
                u0 = _normalize(frame[:, 0])
                v1 = frame[:, 1] - u0 * float(np.dot(frame[:, 1], u0))
                v1 = _normalize(v1)
                w0 = _normalize(np.cross(u0, v1))
                if float(np.dot(w0, frame[:, 2])) < 0.0:
                    w0 = -w0
                frame = np.column_stack((u0, v1, w0))
                state["gizmo"]["basis"] = frame
                state["plane_normal"] = _normalize(frame[:, 2])
            elif handle.startswith("scale_"):
                dy = float(drag["start_xy"][1] - event.y)
                factor = float(np.clip(1.0 + dy * 0.01, 0.10, 20.0))
                state["plane_size"] = float(drag.get("plane_size0", 1.0)) * factor
            else:
                return False
            state["gizmo"]["origin"] = np.asarray(state["plane_origin"], dtype=float)
            _update_plane_visual()
            update_cut_preview()
            _update_gizmo_transform()
            request_render()
            return True

        if handle.startswith("plane_move_"):
            av = np.asarray(drag["axis_vec"], dtype=float)
            h = max(int(render_window.GetSize()[1]), 1)
            ro, rd = _world_ray(event.x, h - event.y)
            t = _closest_axis_parameter(ro, rd, origin, av)
            delta = av * (t - drag["t0"])
            mesh.points = np.asarray(drag["base_mesh"].points) + delta
            state["gizmo"]["origin"] = origin + delta
        elif handle.startswith("translate_"):
            axis = drag["axis"]
            av = _axis_vec(axis)
            h = max(int(render_window.GetSize()[1]), 1)
            ro, rd = _world_ray(event.x, h - event.y)
            t = _closest_axis_parameter(ro, rd, origin, av)
            delta = av * (t - drag["t0"])
            mesh.points = np.asarray(drag["base_mesh"].points) + delta
            state["gizmo"]["origin"] = origin + delta

        elif handle.startswith("rotate_"):
            av = np.asarray(drag["axis_vec"], dtype=float)
            angle = _rotation_drag_angle(drag, event)
            R = _rotation_matrix(av, angle)
            pts = np.asarray(drag["base_mesh"].points, dtype=float)
            if state.get("cutting"):
                # Plane Cut rotation is handled by rotating the complete local
                # frame, so the colored axis being dragged remains the pivot
                # and the cutting plane follows the gizmo exactly.
                frame0 = np.asarray(drag.get("basis0", np.eye(3)), dtype=float)
                frame = R @ frame0
                u0 = _normalize(frame[:, 0])
                v1 = frame[:, 1] - u0 * float(np.dot(frame[:, 1], u0))
                v1 = _normalize(v1)
                w0 = _normalize(np.cross(u0, v1))
                if float(np.dot(w0, frame[:, 2])) < 0.0:
                    w0 = -w0
                frame = np.column_stack((u0, v1, w0))
                state["gizmo"]["basis"] = frame
                state["plane_normal"] = _normalize(frame[:, 2])
                mesh = drag["base_mesh"].copy()
            else:
                mesh.points = (pts - origin) @ R.T + origin

        elif handle.startswith("scale_"):
            axis = drag["axis"]
            dy = float(drag["start_xy"][1] - event.y)
            factor = float(np.clip(1.0 + dy * 0.01, 0.05, 20.0))
            pts = np.asarray(drag["base_mesh"].points, dtype=float)
            if axis == "uniform":
                mesh.points = (pts - origin) * factor + origin
            else:
                av = _axis_vec(axis)
                rel = pts - origin
                parallel = np.outer(np.dot(rel, av), av)
                perpendicular = rel - parallel
                mesh.points = perpendicular + parallel * factor + origin
        else:
            return False

        state["mesh"] = mesh
        drag["changed"] = True
        mapper.SetInputData(mesh)
        _update_gizmo_transform()
        update_ui_states()
        request_render()
        return True

    def _end_gizmo_drag():
        drag = state.get("gizmo_drag")
        state["gizmo_drag"] = None
        if drag and drag.get("handle", "").startswith("rotate_"):
            _hide_rotation_readout()
        if drag and drag.get("changed"):
            commit(state["mesh"].copy(), real_edit=True)
        request_render()

    def _mods(event):
        ctrl = 1 if (event.state & 0x0004) else 0
        shift = 1 if (event.state & 0x0001) else 0
        return ctrl, shift

    def _feed(event):
        ctrl, shift = _mods(event)
        iren.SetEventInformationFlipY(event.x, event.y, ctrl, shift, chr(0), 0, None)

    def orbit_motion(event):
        previous = state["orbit_mouse"]
        if previous is None:
            return False
        state["orbit_mouse"] = (event.x, event.y)
        width, height = render_window.GetSize()
        turntable_orbit(renderer.GetActiveCamera(),
                        event.x - previous[0], event.y - previous[1],
                        width, height)
        renderer.ResetCameraClippingRange()
        request_render()
        return True

    def on_motion(event):
        if _apply_gizmo_drag(event) or orbit_motion(event):
            return
        _feed(event)
        iren.MouseMoveEvent()
        request_render()

    def on_left_press(event):
        handle = _pick_gizmo_handle(event.x, event.y)
        if handle and _begin_gizmo_drag(handle, event):
            view_label.focus_set()
            return
        view_label.focus_set()
        ctrl, shift = _mods(event)
        # Keep the existing modifier gestures (Shift pan, Ctrl spin, etc.).
        # Unmodified left-drag uses the upright orbit instead of VTK's trackball.
        if not ctrl and not shift and not (event.state & (0x0200 | 0x0400)):
            state["orbit_mouse"] = (event.x, event.y)
            return
        _feed(event)
        iren.LeftButtonPressEvent()
        request_render()

    def on_left_release(event):
        if state.get("gizmo_drag"):
            _end_gizmo_drag()
            return
        if state["orbit_mouse"] is not None:
            orbit_motion(event)
            state["orbit_mouse"] = None
            return
        _feed(event)
        iren.LeftButtonReleaseEvent()
        request_render()

    def make_button_handler(method_name, grab_focus=False):
        def handler(event):
            if state["orbit_mouse"] is not None:
                return
            if grab_focus:
                view_label.focus_set()
            _feed(event)
            getattr(iren, method_name)()
            request_render()
        return handler

    view_label.bind("<Motion>", on_motion)
    view_label.bind("<ButtonPress-1>", on_left_press)
    view_label.bind("<ButtonRelease-1>", on_left_release)
    view_label.bind("<ButtonPress-2>", make_button_handler("MiddleButtonPressEvent", True))
    view_label.bind("<ButtonRelease-2>", make_button_handler("MiddleButtonReleaseEvent"))
    view_label.bind("<ButtonPress-3>", make_button_handler("RightButtonPressEvent", True))
    view_label.bind("<ButtonRelease-3>", make_button_handler("RightButtonReleaseEvent"))

    if sys.platform == "win32":
        def on_wheel(event):
            _feed(event)
            if event.delta > 0:
                iren.MouseWheelForwardEvent()
            else:
                iren.MouseWheelBackwardEvent()
            request_render()
        view_label.bind("<MouseWheel>", on_wheel)
    else:
        def on_wheel_up(event):
            _feed(event)
            iren.MouseWheelForwardEvent()
            request_render()
        def on_wheel_down(event):
            _feed(event)
            iren.MouseWheelBackwardEvent()
            request_render()
        view_label.bind("<ButtonPress-4>", on_wheel_up)
        view_label.bind("<ButtonPress-5>", on_wheel_down)

    def on_configure(event):
        if event.width > 1 and event.height > 1:
            render_window.SetSize(event.width, event.height)
            state["size"] = (event.width, event.height)
            request_render()

    view_label.bind("<Configure>", on_configure)

    # ------------------------------------------------------------------
    # Mesh / history logic
    # ------------------------------------------------------------------
    folder = aio_paths.tool_dir(NAME)
    draft_file, draft_info = folder / "draft.vtp", folder / "draft.json"
    originals_file = folder / "opened.json"

    def say(text, color=None):
        status.config(text=text, fg=color or theme.FG_MUTED)

    def update_ui_states():
        mesh = state["mesh"]
        has_mesh = mesh is not None
        free = state["job"] is None
        btn_save.config(state="normal" if has_mesh and free else "disabled")
        btn_clear.config(state="normal" if has_mesh and free else "disabled")
        btn_open.config(state="normal" if free else "disabled")
        cutting_now = bool(state["cut"] and (state["cut"]["running"] or state["cut"]["wanted"]))
        busy = not free or state["send_job"] is not None or cutting_now
        btn_stop.config(state="normal" if busy else "disabled")
        btn_cut_tool.config(state="normal" if (has_mesh and free and not state["cutting"]) else "disabled")
        btn_undo.config(state="normal" if free and state["history_idx"] > 0 else "disabled")
        btn_redo.config(state="normal" if free and state["history_idx"] < len(state["history"]) - 1
                        else "disabled")
        if has_mesh:
            info_label.config(text=f"Model Active\nVerts: {mesh.n_points} | Faces: {mesh.n_cells}")
        else:
            info_label.config(text="No model loaded.\nDrag & drop an STL/OBJ/PLY,\nor use Open Model.")

    def render_mesh(reset_camera=True):
        mesh = state["mesh"]
        if mesh is not None:
            mapper.SetInputData(mesh)
            actor.VisibilityOn()
            if reset_camera:
                renderer.ResetCamera()
                # Present the model straight-on instead of using VTK's
                # default isometric/top-down-ish camera orientation. Y is the
                # viewing direction and Z stays upright for a conventional
                # front view.
                cam = renderer.GetActiveCamera()
                fp = np.array(cam.GetFocalPoint(), dtype=float)
                pos = np.array(cam.GetPosition(), dtype=float)
                distance = max(float(np.linalg.norm(pos - fp)), 1.0)
                cam.SetPosition(float(fp[0]), float(fp[1] - distance), float(fp[2]))
                cam.SetFocalPoint(float(fp[0]), float(fp[1]), float(fp[2]))
                cam.SetViewUp(0.0, 0.0, 1.0)
                renderer.ResetCameraClippingRange()
            if not state.get("cutting"):
                state["gizmo"]["origin"] = np.array(mesh.center, dtype=float)
            _update_gizmo_transform()
        else:
            actor.VisibilityOff()
            state["gizmo"]["visible"] = False
            for a in state["gizmo"]["actors"].values():
                a.VisibilityOff()
        request_render()
        update_ui_states()

    def show_entry(reset_camera=True):
        entry = state["history"][state["history_idx"]]
        state["mesh"] = None if entry["mesh"] is None else entry["mesh"].copy()
        state.update(src=entry["src"], ascii=entry["ascii"], pristine=entry["pristine"])
        state["version"] += 1
        render_mesh(reset_camera)
        schedule_send()

    def commit(mesh, src=..., ascii_file=None, pristine=False, real_edit=False):
        """One action is one Undo step. Only real_edit writes the draft."""
        entry = {"mesh": None if mesh is None else mesh.copy(),
                 "src": state["src"] if src is ... else src,
                 "ascii": state["ascii"] if ascii_file is None else ascii_file,
                 "pristine": pristine}
        history = state["history"][:state["history_idx"] + 1] + [entry]
        state["history"] = history[-HISTORY_LIMIT:]
        state["history_idx"] = len(state["history"]) - 1
        show_entry(reset_camera=not real_edit)
        if real_edit:
            save_draft(entry)

    def undo():
        if state["history_idx"] > 0 and not state["job"]:
            if state["cutting"]:
                close_tool()
            state["history_idx"] -= 1
            show_entry()

    def redo():
        if state["history_idx"] < len(state["history"]) - 1 and not state["job"]:
            if state["cutting"]:
                close_tool()
            state["history_idx"] += 1
            show_entry()

    def clear_model():
        if state["mesh"] is None or state["job"]:
            return
        if state["cutting"]:
            close_tool()
        commit(None, src=None)
        say("Cleared. Undo brings it back. No files were deleted.")

    # ---------------- draft ----------------
    def write_draft(entry, temp):
        entry["mesh"].save(temp)

    def finish_draft(entry, temp):
        os.replace(temp, draft_file)
        draft_info.write_text(json.dumps({"src": entry["src"], "ascii": entry["ascii"]}),
                              encoding="utf-8")

    def save_draft(entry):
        state["draft_ticket"] += 1
        ticket = state["draft_ticket"]
        state["draft_wait"] = entry
        temp = folder / f"draft-{uuid.uuid4().hex}.vtp"
        errors = []

        def work():
            try:
                write_draft(entry, temp)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        worker = threading.Thread(target=work, daemon=True)
        worker.start()

        def check():
            if not state["alive"]:
                return
            if worker.is_alive():
                root.after(100, check)
                return
            try:
                if ticket == state["draft_ticket"] and state["draft_wait"] is entry:
                    if errors:
                        raise errors[0]
                    finish_draft(entry, temp)
                    state["draft_wait"] = None
            except Exception as exc:  # noqa: BLE001
                say(f"Could not autosave: {exc}", theme.DANGER)
            temp.unlink(missing_ok=True)

        root.after(100, check)

    # ---------------- long jobs, with Stop ----------------
    work_dir = folder / "work"
    work_dir.mkdir(exist_ok=True)

    def temp_name(ending=".vtp"):
        return str(work_dir / f"{uuid.uuid4().hex}{ending}")

    def start_process_job(task, temps, mesh, done, failed):
        """Run one task in a worker process. mesh, if given, is its input."""
        job = {"process": None, "temps": temps, "stopped": False}
        errors = []

        def prepare():  # writing the input file must not block the screen
            try:
                if mesh is not None:
                    mesh.save(task["in"])
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))
            if job["stopped"]:
                remove_files(temps)

        preparing = threading.Thread(target=prepare, daemon=True)
        preparing.start()

        def check():
            if not state["alive"] or job["stopped"]:
                return
            if preparing.is_alive():
                root.after(50, check)
                return
            try:
                if errors:
                    raise OSError(errors[0])
                if job["process"] is None:
                    job["process"] = start_worker(json.dumps(task), stdout=subprocess.DEVNULL,
                                                  stderr=subprocess.PIPE)
                try:
                    _out, err = job["process"].communicate(timeout=0.01)
                except subprocess.TimeoutExpired:
                    root.after(50, check)
                    return
                if job["process"].returncode:
                    raise OSError((err.strip().splitlines() or ["the work process ended"])[-1])
                done()
            except Exception as exc:  # noqa: BLE001
                failed(exc)
            remove_files(temps)

        root.after(50, check)
        return job

    def stop_process_job(job):
        if job:
            job["stopped"] = True
            end_process(job["process"])
            remove_files(job["temps"])

    def next_queued():
        if state["queued"] and not state["job"]:
            path, state["queued"] = state["queued"], None
            load_mesh(path)

    def run_job(label, task, temps, done, mesh=None):
        def finished():
            state["job"] = None
            done()
            update_ui_states()
            root.after(1, next_queued)

        def failed(exc):
            state["job"] = None
            say(f"It did not work: {exc}", theme.DANGER)
            update_ui_states()
            root.after(1, next_queued)

        say(label)
        state["job"] = start_process_job(task, temps, mesh, finished, failed)
        update_ui_states()

    def stop_job():
        """Stop everything that is being worked out, at once."""
        job, state["job"] = state["job"], None
        stop_process_job(job)
        send, state["send_job"] = state["send_job"], None
        stop_process_job(send)
        if state["send_after"]:
            root.after_cancel(state["send_after"])
            state["send_after"] = None
        stop_cutter()
        state["queued"] = None
        update_ui_states()
        say("Stopped.")

    def opened_before():
        try:
            return list(json.loads(originals_file.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return []

    def load_mesh(filepath):
        if state["job"]:
            state["queued"] = filepath
            return
        filepath = os.path.abspath(filepath)
        problem, ascii_file = check_file(filepath)
        if problem:
            say(problem, theme.DANGER)
            return
        out = temp_name()

        def done():
            mesh = pv.read(out)
            try:  # remembered so Save as can never write over an original
                originals = [p for p in opened_before() if p != filepath] + [filepath]
                originals_file.write_text(json.dumps(originals[-500:]), encoding="utf-8")
            except OSError as exc:
                say(f"Not opened: could not remember the original ({exc})", theme.DANGER)
                return
            if state["cutting"]:
                close_tool()
            state["gizmo"]["basis"] = np.eye(3, dtype=float)
            commit(mesh, src=filepath, ascii_file=ascii_file, pristine=True)
            say(f"Loaded: {os.path.basename(filepath)}", theme.ACCENT)

        run_job("Opening...", {"op": "load", "in": filepath, "out": out}, [out], done)

    def open_file():
        filepath = filedialog.askopenfilename(parent=root, title="Open Model", filetypes=MESH_FILETYPES)
        if filepath:
            load_mesh(filepath)

    def ending_now():
        ending = os.path.splitext(state["src"] or "")[1].lower()
        return ending if ending in MESH_TYPES else ".stl"

    def is_protected(path):
        def real(p):
            return os.path.normcase(os.path.realpath(p))
        target = real(path)
        if target == real(draft_file) or target.startswith(real(folder / "send") + os.sep):
            return True
        for old in opened_before() + ([state["src"]] if state["src"] else []):
            try:
                if real(old) == target or (os.path.exists(path) and os.path.samefile(old, path)):
                    return True
            except OSError:
                pass
        return False

    def save_file():
        if state["mesh"] is None or state["job"]:
            return
        export_dir = folder / "Exported models"
        export_dir.mkdir(exist_ok=True)
        stem = os.path.splitext(os.path.basename(state["src"] or "model"))[0]
        ending = ending_now()
        types = [(t[1:].upper(), "*" + t) for t in sorted(MESH_TYPES, key=lambda t: t != ending)]
        filepath = filedialog.asksaveasfilename(
            parent=root, title="Export Model", initialdir=str(export_dir),
            initialfile=f"{stem}_edited{ending}", defaultextension=ending, filetypes=types)
        if not filepath:
            return
        if os.path.splitext(filepath)[1].lower() not in MESH_TYPES:
            say("Not saved. The name must end in .stl, .obj or .ply.", theme.DANGER)
            return
        if is_protected(filepath):
            say("Not saved. That is a file you opened (or the app's own). Pick another name.",
                theme.DANGER)
            return
        ending = os.path.splitext(filepath)[1].lower()
        temp = os.path.join(os.path.dirname(filepath), f".{uuid.uuid4().hex}{ending}")
        source = temp_name()

        def done():
            try:
                os.replace(temp, filepath)
            except OSError as exc:
                say(f"Could not save file: {exc}", theme.DANGER)
                return
            say(f"Saved: {os.path.basename(filepath)}", theme.ACCENT)

        run_job("Saving...", {"op": "export", "in": source, "out": temp, "ascii": state["ascii"]},
                [source, temp], done, mesh=state["mesh"].copy())

    # ---------------- Send to: a copy is made in the background ----------------
    def schedule_send():
        if state["send_after"]:
            root.after_cancel(state["send_after"])
        state["send_after"] = root.after(600, make_send_copy)

    def make_send_copy():
        state["send_after"] = None
        if state["mesh"] is None or not state["alive"]:
            return
        if state["send_job"]:
            schedule_send()
            return
        version, ending = state["version"], ending_now()
        send = aio_paths.tool_dir(NAME, "send")
        temp, final = str(send / f"tmp-{uuid.uuid4().hex}{ending}"), str(send / f"model{ending}")
        source = temp_name()
        task = {"op": "export", "in": source, "out": temp, "ascii": state["ascii"]}
        mesh = state["mesh"].copy()
        if state["pristine"] and state["src"] and os.path.isfile(state["src"]):
            task["copy"], mesh = state["src"], None  # unchanged: send it exactly as it is

        def done():
            state["send_job"] = None
            if version == state["version"]:
                os.replace(temp, final)
                state["send_ready"] = (version, final)
            update_ui_states()

        def failed(exc):
            state["send_job"] = None
            say(f"Could not get it ready to send: {exc}", theme.DANGER)
            update_ui_states()

        state["send_job"] = start_process_job(task, [source, temp], mesh, done, failed)
        update_ui_states()

    def files_to_send():
        if state["mesh"] is None:
            return []
        version, path = state["send_ready"]
        if version == state["version"] and path and os.path.isfile(path):
            return [path]
        if state["send_job"] or state["send_after"]:
            say("Getting it ready to send, try again in a moment.", theme.WARNING)
        else:
            say("The send copy was stopped or failed. Change the model, or open it again.", theme.WARNING)
        return []

    # ------------------------------------------------------------------
    # Plane-cut tool
    # ------------------------------------------------------------------
    def _normalize(v):
        v = np.asarray(v, dtype=float)
        n = float(np.linalg.norm(v))
        return v / max(n, 1e-12)

    def _plane_basis(normal):
        """Return two perpendicular in-plane axes for the visual plane."""
        n = _normalize(normal)
        ref = np.array((0.0, 0.0, 1.0))
        if abs(float(np.dot(n, ref))) > 0.9:
            ref = np.array((0.0, 1.0, 0.0))
        u = _normalize(np.cross(n, ref))
        v = _normalize(np.cross(n, u))
        return u, v

    def _update_plane_visual():
        actor_plane = state.get("plane_actor")
        if actor_plane is None:
            return
        source = state.get("plane_source")
        if source is None:
            return
        origin = np.asarray(state["plane_origin"], dtype=float)
        normal = _normalize(state["plane_normal"])
        frame = np.asarray(state.get("gizmo", {}).get("basis", np.eye(3)), dtype=float)
        # Keep the visual plane aligned with the same X/Y frame used by the
        # gizmo. Its normal is the frame's Z axis.
        if frame.shape == (3, 3):
            u = _normalize(frame[:, 0])
            v = _normalize(frame[:, 1])
            # If the frame has not been aligned yet, fall back to a stable basis.
            if abs(float(np.dot(_normalize(np.cross(u, v)), normal))) < 0.9:
                u, v = _plane_basis(normal)
        else:
            u, v = _plane_basis(normal)
        size = float(max(state.get("plane_size", 1.0), 1e-6))
        half = size * 0.5
        source.SetOrigin(*(origin - u * half - v * half))
        source.SetPoint1(*(origin + u * half - v * half))
        source.SetPoint2(*(origin - u * half + v * half))
        source.Update()
        actor_plane.VisibilityOn()

    def update_cut_preview(*_args):
        mesh = state["mesh"]
        if mesh is None or not state.get("cutting"):
            return
        _update_plane_visual()
        cut = state["cut"]
        if cut is None:
            return
        # only the newest plane position is worked out
        cut["wanted"] = {"op": "cut", "in": cut["source"],
                         "origin": [float(v) for v in state["plane_origin"]],
                         "normal": [float(v) for v in _normalize(state["plane_normal"])],
                         "cap": bool(cap_cut_var.get())}
        cut["fresh"] = False
        send_cut()
        update_ui_states()
        request_render()

    def send_cut():
        cut = state["cut"]
        if cut is None or cut["running"] or cut["wanted"] is None:
            return
        if not cut["source_ready"]:
            return
        task, cut["wanted"] = cut["wanted"], None
        task.update(id=uuid.uuid4().hex, out=temp_name())
        try:
            if state["cutter"] is None:
                process = start_worker("serve", stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL)
                replies = queue.Queue()

                def listen():
                    for line in process.stdout:
                        replies.put(line)
                    replies.put(None)

                threading.Thread(target=listen, daemon=True).start()
                state["cutter"] = (process, replies)
            state["cutter"][0].stdin.write(json.dumps(task) + "\n")
            state["cutter"][0].stdin.flush()
        except OSError as exc:
            stop_cutter()
            say(f"Could not work out the cut: {exc}", theme.DANGER)
            return
        cut["running"] = task
        update_ui_states()
        root.after(30, check_cut, cut, task)

    def check_cut(cut, task):
        if not state["alive"] or state["cut"] is not cut or cut["running"] is not task:
            return
        try:
            line = state["cutter"][1].get_nowait()
        except queue.Empty:
            root.after(30, check_cut, cut, task)
            return
        cut["running"] = None
        answer = json.loads(line) if line else {"error": "the work process ended"}
        if not line:
            end_process(state["cutter"][0])
            state["cutter"] = None
        if "error" in answer:
            cut["accept"] = False
            say(f"Could not work out the cut: {answer['error']}", theme.DANGER)
        else:
            state["preview_mesh"] = pv.read(task["out"])
            preview_mapper.SetInputData(state["preview_mesh"])
            preview_actor.VisibilityOn()
            cut["fresh"] = cut["wanted"] is None
            request_render()
        remove_files([task["out"]])
        send_cut()
        update_ui_states()
        if cut["accept"] and cut["fresh"]:
            accept_cut()

    def stop_cutter():
        """End the preview process. Moving the plane starts a new one."""
        cutter, state["cutter"] = state["cutter"], None
        if cutter:
            end_process(cutter[0])
        cut = state["cut"]
        if cut:
            if cut["running"]:
                remove_files([cut["running"]["out"]])
            cut.update(running=None, wanted=None, accept=False)

    def open_cut(mesh):
        cut = {"source": temp_name(), "source_ready": False, "wanted": None,
               "running": None, "fresh": False, "accept": False}
        state["cut"] = cut
        copy, errors = mesh.copy(), []

        def write():
            try:
                copy.save(cut["source"])
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))
            if state["cut"] is not cut:
                remove_files([cut["source"]])

        writer = threading.Thread(target=write, daemon=True)
        writer.start()

        def check():
            if not state["alive"] or state["cut"] is not cut:
                return
            if writer.is_alive():
                root.after(30, check)
            elif errors:
                say(f"Could not start the cut: {errors[0]}", theme.DANGER)
            else:
                cut["source_ready"] = True
                send_cut()

        root.after(30, check)

    def start_plane_cut():
        mesh = state["mesh"]
        if mesh is None:
            return
        state["cutting"] = True
        state["preview_mesh"] = None
        tool_panel.pack(fill="x", padx=10, pady=(4, 8))
        actor.GetProperty().SetOpacity(0.4)

        state["plane_origin"] = np.array(mesh.center, dtype=float)
        state["gizmo"]["basis"] = np.eye(3, dtype=float)
        state["plane_normal"] = np.array((0.0, 0.0, 1.0), dtype=float)
        # Large enough to frame the object, with room to rotate the plane.
        b = np.asarray(mesh.bounds, dtype=float)
        span = max(float(b[1] - b[0]), float(b[3] - b[2]), float(b[5] - b[4]), 1e-3)
        state["plane_size"] = span * 1.7
        state["gizmo"]["origin"] = state["plane_origin"].copy()

        plane_source = vtkPlaneSource()
        plane_source.SetXResolution(1)
        plane_source.SetYResolution(1)
        state["plane_source"] = plane_source
        plane_mapper = vtkPolyDataMapper()
        plane_mapper.SetInputConnection(plane_source.GetOutputPort())
        plane_actor = vtkActor()
        plane_actor.SetMapper(plane_mapper)
        plane_actor.GetProperty().SetColor(0.30, 0.55, 0.95)
        plane_actor.GetProperty().SetOpacity(0.14)
        plane_actor.GetProperty().SetAmbient(0.85)
        plane_actor.GetProperty().SetDiffuse(0.15)
        plane_actor.PickableOff()
        renderer.AddActor(plane_actor)
        state["plane_actor"] = plane_actor

        open_cut(mesh)
        _update_plane_visual()
        update_cut_preview()
        _update_gizmo_transform()
        update_ui_states()

    def close_tool():
        stop_cutter()
        cut, state["cut"] = state["cut"], None
        if cut:
            remove_files([cut["source"]])
        plane_actor = state.get("plane_actor")
        if plane_actor is not None:
            plane_actor.VisibilityOff()
            try:
                renderer.RemoveActor(plane_actor)
            except Exception:
                pass
        state["plane_actor"] = None
        state["plane_source"] = None
        state["plane_origin"] = np.array((0.0, 0.0, 0.0), dtype=float)
        state["plane_normal"] = np.array((0.0, 0.0, 1.0), dtype=float)
        state["cutting"] = False
        state["gizmo_drag"] = None
        tool_panel.pack_forget()
        actor.GetProperty().SetOpacity(1.0)
        preview_actor.VisibilityOff()
        g = state.get("gizmo")
        if g is not None and state.get("mesh") is not None:
            g["origin"] = np.array(state["mesh"].center, dtype=float)
        _update_gizmo_transform()
        render_mesh(reset_camera=False)

    def accept_cut():
        cut = state["cut"]
        if cut is None:
            return
        if not cut["fresh"]:  # never accept a preview of an older plane position
            cut["accept"] = True
            say("Finishing the cut... Stop cancels.")
            if not cut["running"] and cut["wanted"] is None:
                update_cut_preview()
            return
        preview = state["preview_mesh"]
        accepted = preview.copy() if preview is not None and preview.n_points > 0 else None
        close_tool()
        if accepted is not None:
            commit(accepted, real_edit=True)
            say("Cut made.", theme.ACCENT)

    def cancel_cut():
        close_tool()

    def on_paths(paths):
        if paths:
            load_mesh(paths[0])

    theme.enable_drop(root, [container], on_paths)
    container.load = load_mesh
    root.after(100, request_render)  # first paint, once layout has settled

    # Start with an empty model, then bring back the last real edit if there is one.
    state["history"] = [{"mesh": None, "src": None, "ascii": False, "pristine": False}]
    state["history_idx"] = 0
    update_ui_states()
    if draft_file.is_file():
        out = temp_name()

        def restored():
            mesh = pv.read(out)
            try:
                info = json.loads(draft_info.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                info = {}
            state["history"] = []
            state["history_idx"] = -1
            commit(mesh, src=info.get("src"), ascii_file=bool(info.get("ascii")))
            say("Your last work is back.")

        run_job("Bringing back your work...", {"op": "load", "in": str(draft_file), "out": out},
                [out], restored)

    def cleanup():
        if not state["alive"]:
            return
        try:
            close_tool()
        except Exception:
            pass
        stop_process_job(state["job"])
        stop_process_job(state["send_job"])
        state["alive"] = False
        state["orbit_mouse"] = None
        state["job"] = state["send_job"] = None
        for key in ("render_after_id", "send_after"):
            if state.get(key) is not None:
                try:
                    root.after_cancel(state[key])
                except Exception:
                    pass
        entry = state["draft_wait"]
        if entry is not None:  # a real edit is still waiting to be saved
            state["draft_ticket"] += 1
            temp = folder / f"draft-{uuid.uuid4().hex}.vtp"
            try:
                write_draft(entry, temp)
                finish_draft(entry, temp)
            except Exception:
                pass
            temp.unlink(missing_ok=True)
        remove_files([*(folder / "send").glob("tmp-*"), *work_dir.glob("*")])
        try:
            render_window.Finalize()
        except Exception:
            pass

    return container, cleanup


def receive(page, paths):
    page.load(paths[0])
