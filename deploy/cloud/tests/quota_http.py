"""Append to the offline realm login probe. Never send data to an external provider."""
import hashlib
import json

token = login()
client = requests.Session()
client.trust_env = False
client.headers["Authorization"] = "Bearer " + token


def request(method, path, status=200, **kwargs):
    response = client.request(method, ORIGIN + "/api/" + path, timeout=40, allow_redirects=False, **kwargs)
    if response.status_code != status:
        raise RuntimeError(f"Unexpected quota probe HTTP {response.status_code}, expected {status}")
    if status == 200 or status == 201:
        return response.json()


block = 5 << 20
raw = b"%PDF-" + b"x"*block + b"%%EOF"
if phase == "reject":
    library = next(row["id"] for row in request("GET", "contract-libraries") if row["permission"] == "admin")
    contract = request("POST", "contracts", 201, json=dict(
        library_id=library, number="SYN-QUOTA", title="Synthetic quota", kind="service"))["id"]
    info = dict(target=dict(library_id=library, contract_id=contract, expected_version_no=0),
                filename="probe.pdf", size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
    request("POST", "uploads", 429, headers={"Idempotency-Key": "quota-test"}, json=info)
    print(json.dumps(info))
else:
    if phase == "resume":
        op = data
        assert request("GET", op + "/parts")["missing"] == [2]
        n, offset = 2, block
    else:
        op = "uploads/" + request("POST", "uploads", headers={"Idempotency-Key": "quota-test"}, json=data)["id"]
        n, offset = 1, 0
    body = raw[offset:offset+block]
    request("PUT", op + "/parts/" + str(n), data=body,
            headers={"Content-Range": f"bytes {offset}-{offset+len(body)-1}/{len(raw)}",
                     "X-Part-SHA256": hashlib.sha256(body).hexdigest()})
    if n == 2:
        assert request("POST", op + "/complete")["state"] == "staged"
    print(json.dumps(op))
