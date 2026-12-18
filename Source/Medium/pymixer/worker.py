"""PyMixer's heavy work. Runs in its own process, so Stop can end it at any moment."""
import json
import shutil
import sys


def write_mesh(mesh, path, ascii_file):
    import os
    from vtkmodules.vtkIOGeometry import vtkOBJWriter, vtkSTLWriter
    from vtkmodules.vtkIOPLY import vtkPLYWriter
    ending = os.path.splitext(path)[1].lower()
    writer = {".stl": vtkSTLWriter, ".ply": vtkPLYWriter, ".obj": vtkOBJWriter}[ending]()
    mesh = mesh.extract_surface()
    if ending == ".stl":
        mesh = mesh.triangulate()
    writer.SetFileName(path)
    writer.SetInputData(mesh)
    if ending != ".obj":
        writer.SetFileTypeToASCII() if ascii_file else writer.SetFileTypeToBinary()
    writer.Write()
    if not os.path.isfile(path) or not os.path.getsize(path):
        raise OSError("the model was not written")


def with_normals(mesh):
    return mesh.compute_normals(point_normals=True, cell_normals=False,
                                auto_orient_normals=True, inplace=False)


def cut(mesh, origin, normal, cap):
    preview = mesh.clip(normal=normal, origin=origin)
    if cap and preview.n_points:
        b = mesh.bounds
        span = max(b[1] - b[0], b[3] - b[2], b[5] - b[4], 1e-3)
        preview = preview.extract_surface().triangulate().fill_holes(hole_size=span * 10.0)
        preview = with_normals(preview)
    return preview.extract_surface()


def run(task, cache):
    import pyvista as pv
    if task["op"] == "load":
        mesh = pv.read(task["in"])
        if not mesh.n_points or not mesh.n_cells:
            raise ValueError("the model has no faces")
        with_normals(mesh.extract_surface()).save(task["out"])
    elif task["op"] == "export":
        if task.get("copy"):
            shutil.copyfile(task["copy"], task["out"])
        else:
            write_mesh(pv.read(task["in"]), task["out"], task["ascii"])
    elif task["op"] == "cut":
        if cache.get("path") != task["in"]:
            cache.update(path=task["in"], mesh=pv.read(task["in"]))
        cut(cache["mesh"], task["origin"], task["normal"], task["cap"]).save(task["out"])


if __name__ == "__main__":
    if sys.argv[1] == "serve":  # one cut per input line, until PyMixer ends the process
        cache, reply = {}, sys.stdout
        sys.stdout = sys.stderr  # library messages must not mix with the replies
        for line in sys.stdin:
            task = json.loads(line)
            try:
                run(task, cache)
                answer = {"id": task["id"]}
            except Exception as exc:  # noqa: BLE001
                answer = {"id": task["id"], "error": str(exc)}
            print(json.dumps(answer), file=reply, flush=True)
    else:
        run(json.loads(sys.argv[1]), {})
