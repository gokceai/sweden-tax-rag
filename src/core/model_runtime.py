from threading import RLock


# Transformers model loading can change the default tensor device while it runs.
model_runtime_lock = RLock()
