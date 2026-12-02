# Third-party models

## `face_landmarks.onnx`

- **What it does**: locates 478 points on a real face (MediaPipe Face Mesh V2) for the face morphing of memory videos (`videos/services/mesh.py`). It only finds points; nothing is generated.
- **Source**: Google MediaPipe Face Landmarker, converted to ONNX in [fernandotonon/QtMeshEditor-facemesh-onnx](https://huggingface.co/fernandotonon/QtMeshEditor-facemesh-onnx).
- **Licence**: Apache-2.0 (code and weights), as stated by that repository.
- **File**: sha256 `d16e5a55e6a480284d468ee32469692464049518c311662ab3956681de31e3e9`, 4 920 979 bytes.
- **Interface**: input `[1,256,256,3]` RGB in [0,1] (a face crop); outputs 478 × (x, y, z) in pixels of the crop, a face-presence logit and an auxiliary score. Loaded with OpenCV (`cv2.dnn`) like the other models; never downloaded at run time.
