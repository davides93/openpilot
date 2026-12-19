"""Stampa ingressi/uscite dei modelli ONNX (per progettare il runner mobile)."""
import sys

import onnxruntime as ort

for path in sys.argv[1:]:
  s = ort.InferenceSession(path, providers=["CPUExecutionProvider"])
  print(f"== {path}")
  for i in s.get_inputs():
    print("IN ", i.name, i.shape, i.type)
  for o in s.get_outputs():
    print("OUT", o.name, o.shape, o.type)
  meta = s.get_modelmeta()
  m = meta.custom_metadata_map
  print("META keys", list(m.keys()))
  if "output_slices" in m:
    import base64
    import pickle
    print("SLICES", pickle.loads(base64.b64decode(m["output_slices"])))  # file ufficiale openpilot
