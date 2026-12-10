import hashlib, json, time, urllib.request, urllib.error

BASE = "http://127.0.0.1:"
LB = 31080
TASK_ID = "2129842891969335300"
OUT = r"F:\Study\postgraduate\毕业论文\security_model\tmp\m2-06-reads.json"


def call(port, method, path, headers=None, timeout=20):
    req = urllib.request.Request(BASE + str(port) + path, method=method,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode(), r.headers.get("X-Security-Model-Instance")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(), e.headers.get("X-Security-Model-Instance")


def login(port, user):
    status, body, _ = call(port, "POST", "/auth/login", None)
    # login needs a body; do it explicitly
    data = json.dumps({"username": user, "password": "123456"}).encode()
    req = urllib.request.Request(BASE + str(port) + "/auth/login", data=data, method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())["token"]


token = login(31081, "admin")
headers = {"Authorization": token if token.startswith("Bearer ") else "Bearer " + token}
path = "/api/pre-defense/%s" % TASK_ID

samples = []
for _ in range(40):
    status, body, inst = call(LB, "GET", path, headers)
    samples.append({"status": status, "instance": inst,
                    "sha256": hashlib.sha256(body.encode()).hexdigest(),
                    "taskId": (json.loads(body).get("taskId") if status == 200 else None)})
    time.sleep(0.02)

direct = {}
for port, name in ((31081, "api-a"), (31082, "api-b")):
    status, body, inst = call(port, "GET", path, headers)
    direct[name] = {"status": status, "instance": inst,
                    "sha256": hashlib.sha256(body.encode()).hexdigest(),
                    "body": json.loads(body) if status == 200 else body[:300]}

instances = {}
for sample in samples:
    instances[sample["instance"]] = instances.get(sample["instance"], 0) + 1
hashes = {sample["sha256"] for sample in samples}
out = {
    "taskId": TASK_ID,
    "requests": len(samples),
    "byInstance": instances,
    "distinctHashes": sorted(hashes),
    "allOk": all(sample["status"] == 200 for sample in samples),
    "allSameTask": all(sample["taskId"] == TASK_ID for sample in samples),
    "direct": direct,
    "samples": samples,
}
json.dump(out, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
print(json.dumps({k: v for k, v in out.items() if k != "samples"}, ensure_ascii=False, indent=2))
