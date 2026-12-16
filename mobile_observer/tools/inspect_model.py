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
