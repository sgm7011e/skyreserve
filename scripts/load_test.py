# REQ17 & REQ18: Load testing and performance analysis
import httpx
import time
import math
from concurrent.futures import ThreadPoolExecutor

URL = "http://backend:8000"

with httpx.Client(base_url=URL, timeout=10) as client:
    health = client.get("/health").json()

    if health["duffel_mode"] != "mock":
        raise SystemExit("Run load testing in mock mode only.")

    def request(i):
        start = time.perf_counter()
        try:
            response = client.get("/api/flights")
            success = response.status_code == 200
        except httpx.RequestError:
            success = False

        return time.perf_counter() - start, success

    for users in [1, 5, 10, 20]:
        start = time.perf_counter()

        with ThreadPoolExecutor(max_workers=users) as pool:
            results = list(pool.map(request, range(100)))

        duration = time.perf_counter() - start
        times = sorted(r[0] for r in results)
        errors = sum(not r[1] for r in results)

        print(f"\nConcurrent users: {users}")
        print(f"Average latency: {sum(times)/len(times)*1000:.2f} ms")
        print(f"P95 latency: {times[math.ceil(0.95*len(times))-1]*1000:.2f} ms")
        print(f"Throughput: {(100-errors)/duration:.2f} requests/s")
        print(f"Failed requests: {errors}/100")