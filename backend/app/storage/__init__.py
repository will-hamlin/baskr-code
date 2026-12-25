"""
Storage layer.

Two stores with different durability guarantees back the app:

  - ``db``            — durable Postgres system of record (user data)
  - ``redis_client``  — rebuildable Redis working layer (caches, metrics, index)

Application code should go through the unified ``store`` facade rather than
importing ``db`` or ``redis_client`` directly — ``store`` owns the routing map
of which entity lives where. See ``store.py``.
"""
