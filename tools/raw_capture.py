#!/usr/bin/env python3
"""
Raw Pi-Camera diagnostic capture — bypasses the whole CCTV pipeline.

Purpose
-------
Isolate the "pink / magenta frame" fault by talking to the sensor DIRECTLY
(via picamera2/libcamera), with none of the app's colour handling, resizing,
encoding or overlays in the way. Whatever colour shows up here is coming
straight from the hardware/driver.

Modes
-----
  still   one processed JPEG (ISP-processed RGB)
  dng     one RAW Bayer frame (.dng) — pure sensor data, zero processing
  video   N seconds of raw-ish H.264 video (no app encoding)
  meta    dump sensor metadata (model, gains, WB, exposure) as JSON

Usage (on the Pi)
-----------------
  python3 tools/raw_capture.py still  -o /tmp/raw_still.jpg
  python3 tools/raw_capture.py dng    -o /tmp/raw_frame.dng
  python3 tools/raw_capture.py video  -o /tmp/raw_video.h264 --secs 5
  python3 tools/raw_capture.py meta

Interpretation
--------------
  • still is PINK  +  dng is PINK   → hardware/optics (NoIR filter / cable).
  • still is NORMAL                 → the pink came from OUR pipeline, not HW.
"""

import argparse
import json
import sys
import time


def _import_picamera2():
    try:
        from picamera2 import Picamera2  # noqa: N813
        return Picamera2
    except Exception as exc:  # pragma: no cover - hardware-only path
        sys.stderr.write(
            "\nERROR: could not import picamera2 (%s).\n"
            "Install it with:  sudo apt install -y python3-picamera2\n\n" % exc
        )
        sys.exit(2)


def cmd_meta(Picamera2, args):
    """Print identifying + live sensor metadata."""
    picam = Picamera2()
    cfg = picam.create_preview_configuration(main={"size": (args.width, args.height)})
    picam.configure(cfg)
    picam.start()
    time.sleep(args.warmup)  # let AE/AWB settle
    md = picam.capture_metadata()

    def _g(k):
        return md.get(k)

    info = {
        "camera_model": getattr(picam.camera, "_Model", None) or md.get("SensorSensitivity"),
        "controls_available": sorted(getattr(picam, "camera_controls", {}).keys()),
        "metadata": {
            "ExposureTime_us": _g("ExposureTime"),
            "AnalogueGain": _g("AnalogueGain"),
            "DigitalGain": _g("DigitalGain"),
            "ColourTemperature_K": _g("ColourTemperature"),
            "ColourGains(R,B)": _g("ColourGains"),
            "Lux": _g("Lux"),
            "AeLocked": _g("AeLocked"),
            "AwbbMode_present": "AwbMode" in str(md.keys()),
        },
    }
    picam.stop()
    picam.close()
    print(json.dumps(info, indent=2, default=str))


def cmd_still(Picamera2, args):
    """Capture one ISP-processed JPEG."""
    picam = Picamera2()
    cfg = picam.create_still_configuration(main={"size": (args.width, args.height)})
    picam.configure(cfg)
    picam.start()
    time.sleep(args.warmup)
    picam.capture_file(args.output)
    picam.stop()
    picam.close()
    print(f"[ok] still written -> {args.output}")


def cmd_dng(Picamera2, args):
    """Capture one RAW Bayer frame as .dng (pure sensor, no processing)."""
    picam = Picamera2()
    cfg = picam.create_still_configuration(raw={})
    picam.configure(cfg)
    picam.start()
    time.sleep(args.warmup)
    # capture_request gives access to the raw stream for DNG save
    req = picam.capture_request()
    req.save_dng(args.output)
    req.release()
    picam.stop()
    picam.close()
    print(f"[ok] RAW dng written -> {args.output}  "
          "(open in a RAW viewer; pink here == sensor-level)")


def cmd_video(Picamera2, args):
    """Record N seconds of video straight from the encoder (minimal processing)."""
    from picamera2.encoders import H264Encoder  # imported lazily (HW-only)

    picam = Picamera2()
    cfg = picam.create_video_configuration(main={"size": (args.width, args.height)})
    picam.configure(cfg)
    enc = H264Encoder(bitrate=args.bitrate)
    picam.start()
    time.sleep(args.warmup)
    picam.start_recording(enc, args.output)
    print(f"[..] recording {args.secs}s -> {args.output}")
    time.sleep(args.secs)
    picam.stop_recording()
    picam.stop()
    picam.close()
    print(f"[ok] video written -> {args.output}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Raw Pi-camera diagnostic capture")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def _common(p):
        p.add_argument("--width", type=int, default=1640)
        p.add_argument("--height", type=int, default=1232)
        p.add_argument("--warmup", type=float, default=2.0,
                       help="seconds to let AE/AWB settle")

    ps = sub.add_parser("still", help="one processed JPEG"); _common(ps)
    ps.add_argument("-o", "--output", default="/tmp/raw_still.jpg")
    ps.set_defaults(fn=cmd_still)

    pd = sub.add_parser("dng", help="one RAW Bayer .dng"); _common(pd)
    pd.add_argument("-o", "--output", default="/tmp/raw_frame.dng")
    pd.set_defaults(fn=cmd_dng)

    pv = sub.add_parser("video", help="N seconds of video"); _common(pv)
    pv.add_argument("-o", "--output", default="/tmp/raw_video.h264")
    pv.add_argument("--secs", type=float, default=5.0)
    pv.add_argument("--bitrate", type=int, default=8_000_000)
    pv.set_defaults(fn=cmd_video)

    pm = sub.add_parser("meta", help="dump sensor metadata"); _common(pm)
    pm.set_defaults(fn=lambda P, a: cmd_meta(P, a))

    args = ap.parse_args(argv)
    Picamera2 = _import_picamera2()
    args.fn(Picamera2, args)


if __name__ == "__main__":
    main()
