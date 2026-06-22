import importlib.util
import os

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
app_path = os.path.join(ROOT, 'app.py')
import sys
spec = importlib.util.spec_from_file_location('app', app_path)
app = importlib.util.module_from_spec(spec)
sys.path.insert(0, ROOT)
spec.loader.exec_module(app)

samples = [0, 50.32, 100]
print('samples ->', samples)
labels, counts = app.build_similarity_distribution(samples)
print('labels ->', labels)
print('counts ->', counts)
