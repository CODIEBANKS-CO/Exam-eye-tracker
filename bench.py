"""
bench.py - how many candidates can THIS computer watch at once?

Run it on the exam computer (the one that will run `python exam_app.py`), when nothing else heavy is open:

    python bench.py                  uses your webcam for one picture of your face (look at the camera)
    python bench.py --image me.jpg   or use a photo with one face in it
    python bench.py --seconds 10 --max 16

It does what the exam computer does for every candidate picture (decode the JPEG a browser sends, find the face,
work out gaze, head and eyes) for 1, 2, 4, 8 ... candidates at the same time, each with its own face model as the
exam does now, and prints how many pictures per second the computer manages and how many candidates that is.
Nothing is saved and no exam is touched. The result depends on your processor, so run it on the real computer.
"""

import argparse
import os
import sys
import threading
import time

import cv2
import numpy as np

from facelib import config as cfg, gate


def get_picture(args):
    """One 640-pixel-wide JPEG with a face in it, like the ones the browsers send."""
    if args.image:
        frame = cv2.imread(args.image)
        if frame is None:
            raise SystemExit(f"Cannot read the picture {args.image}.")
    else:
        from facelib.camera import open_camera
        cap = open_camera()
        frame = None
        print("Look at the camera ... taking a picture in 3 seconds.")
        end = time.time() + 3
        while time.time() < end:
            ok, f = cap.read()
            if ok:
                frame = f
        cap.release()
        if frame is None:
            raise SystemExit("The camera gave no picture. Use --image me.jpg instead.")
    width = cfg.BROWSER_FRAME_WIDTH
    if frame.shape[1] != width:
        frame = cv2.resize(frame, (width, round(frame.shape[0] * width / frame.shape[1])))
    ok, jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, int(cfg.BROWSER_FRAME_QUALITY * 100)])
    return jpeg.tobytes()


def worker(jpeg, stop_at, counts, times, index, ready, go):
    """What one candidate's analysis does with each picture, as fast as it can."""
    import mediapipe as mp
    from mediapipe.tasks import python as mp_python
    from mediapipe.tasks.python import vision
    from facelib.analysis import Analyzer
    options = vision.FaceLandmarkerOptions(
        base_options=mp_python.BaseOptions(model_asset_path=cfg.LANDMARKER_PATH),
        running_mode=vision.RunningMode.VIDEO, num_faces=2, output_face_blendshapes=cfg.USE_BLENDSHAPES,
        min_face_detection_confidence=0.5, min_tracking_confidence=0.5)
    with vision.FaceLandmarker.create_from_options(options) as landmarker:
        analyzer, ts, n, spent = Analyzer(), 0, 0, 0.0
        ready.append(index)
        go.wait()
        while time.time() < stop_at[0]:
            t0 = time.perf_counter()
            frame = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
            frame = cv2.flip(frame, 1)
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            rgb = cv2.cvtColor(analyzer.model_input(frame, gray), cv2.COLOR_BGR2RGB)
            ts += 33
            with gate.inference():
                result = landmarker.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), ts)
            analyzer.analyse(result, frame, gray, time.time())
            spent += time.perf_counter() - t0
            n += 1
        counts[index], times[index] = n, spent


def run(jpeg, candidates, seconds):
    counts, times, ready, go, stop_at = {}, {}, [], threading.Event(), [0.0]
    threads = [threading.Thread(target=worker, args=(jpeg, stop_at, counts, times, i, ready, go), daemon=True)
               for i in range(candidates)]
    for t in threads:
        t.start()
    while len(ready) < candidates and any(t.is_alive() for t in threads):
        time.sleep(0.05)
    cpu0, wall0 = time.process_time(), time.time()
    stop_at[0] = wall0 + seconds
    go.set()
    for t in threads:
        t.join()
    wall, cpu = time.time() - wall0, time.process_time() - cpu0
    total = sum(counts.values())
    if not total:
        raise SystemExit("No picture was analysed. Is the face model downloaded? (Run python exam_app.py once.)")
    return {"candidates": candidates, "per_second": total / wall,
            "ms_per_picture": 1000 * sum(times.values()) / total, "cpu_cores": cpu / wall}


def main(argv=None):
    p = argparse.ArgumentParser(description="How many candidates can this computer watch at once?")
    p.add_argument("--image", help="a picture with one face in it, instead of the webcam")
    p.add_argument("--seconds", type=float, default=8.0, help="how long to test each size (default 8)")
    p.add_argument("--max", type=int, default=16, help="the most candidates to try at once (default 16)")
    p.add_argument("--workers", type=int, help="most pictures the face model works on at once: 0 = automatic (the default), -1 = no limit")
    args = p.parse_args(argv)
    if args.workers is not None:
        cfg.ANALYSIS_WORKERS = args.workers

    from gaze_demo import prepare_landmarker_model
    prepare_landmarker_model()
    jpeg = get_picture(args)
    print(f"Picture: {len(jpeg) // 1024} KB. Processor cores: {os.cpu_count()}. "
          f"Face model runs at once: {gate.limit() or 'no limit'}.\n")
    print(f"{'candidates':>10} {'pictures/s':>11} {'ms each':>8} {'cores used':>11}")
    sizes, n = [], 1
    while n <= args.max:
        sizes.append(n)
        n *= 2
    best = None
    for size in sizes:
        r = run(jpeg, size, args.seconds)
        print(f"{r['candidates']:>10} {r['per_second']:>11.1f} {r['ms_per_picture']:>8.0f} {r['cpu_cores']:>11.1f}")
        if best is None or r["per_second"] > best["per_second"]:
            best = r
    print()
    fps, spare = cfg.BROWSER_FRAME_FPS, 0.7        # keep 30% in reserve for the web server, the grid and the pictures
    print(f"Best: {best['per_second']:.0f} pictures per second (with {best['candidates']} at once).")
    print(f"During the exam each candidate sends {fps:g} pictures per second, so this computer can watch about "
          f"{int(best['per_second'] * spare / fps)} candidates and still have room to spare.")
    print(f"At 2 pictures per second each it would be about {int(best['per_second'] * spare / 2)}.")
    print("Send me this table so the speed work can be aimed at the real limit.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
