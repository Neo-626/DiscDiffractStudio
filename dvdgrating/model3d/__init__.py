"""3D models on the disc.

A posed model is read from a glTF binary file (.glb) by gltf.py (numpy and PIL only); the window shows it in 3D to
choose the camera arc (arc.py), render.py draws the views along the arc on the graphics card for the preview, and the
image is written from the model itself (holo/points.py), searched into bytes the recorder writes as planned.

scene.py: the posed triangles, materials and textures of one file (cached), the parts, the warnings about the usual
export mistakes, and the mesh file the window draws (DDMESH1)."""
