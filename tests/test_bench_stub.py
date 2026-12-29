"""Check bench.py's flow with a stand-in face model (the real model cannot be downloaded here)."""
import os, sys, types, time
sys.path.insert(0, os.getcwd())
import numpy as np, cv2
import gaze_demo
gaze_demo.prepare_landmarker_model = lambda: None
from mediapipe.tasks.python import vision
class FakeLM:
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def detect_for_video(self, img, ts): time.sleep(0.01); return types.SimpleNamespace(face_landmarks=[], face_blendshapes=[])
vision.FaceLandmarker.create_from_options = staticmethod(lambda o: FakeLM())
from facelib import analysis
analysis.Analyzer.analyse = lambda self, result, frame, gray, now=None: None
img = os.path.join(os.environ.get("TMPDIR", "/tmp"), "bench_face.jpg")
cv2.imwrite(img, np.random.randint(0, 255, (480, 640, 3), np.uint8))
import bench
sys.exit(bench.main(["--image", img, "--seconds", "1.5", "--max", "4"]))
