"""A few requests to a bucket in Garage, with Python's own libraries only."""

import hashlib
import hmac
import urllib.request
from datetime import UTC, datetime
from urllib.parse import quote, urlsplit
from xml.etree import ElementTree

# For one request, so that a Garage that doesn't answer can't hold up the clean-up.
TIMEOUT = 60


class S3:
    """A bucket at `endpoint`, such as http://10.77.0.10:3900, and a key for it."""

    def __init__(self, endpoint, region, bucket, key_id, secret):
        self.endpoint = endpoint
        self._region = region
        self._bucket = bucket
        self._key_id = key_id
        self._secret = secret

    def login(self):
        """What another client needs to use the bucket."""
        return {"endpoint": self.endpoint, "region": self._region, "bucket": self._bucket, "key_id": self._key_id, "secret": self._secret}

    def signed(self, method, name="", **query):
        """The path of a request for one object, or for the bucket, that needs no other login for a day (AWS signature 4)."""
        now = f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}"
        scope = f"{now[:8]}/{self._region}/s3/aws4_request"
        path = quote(f"/{self._bucket}/{name}" if name else f"/{self._bucket}")
        query |= {
            "X-Amz-Algorithm": "AWS4-HMAC-SHA256", "X-Amz-Credential": f"{self._key_id}/{scope}", "X-Amz-Date": now,
            "X-Amz-Expires": "86400", "X-Amz-SignedHeaders": "host",
        }
        asked = "&".join(f"{quote(k, safe='')}={quote(v, safe='')}" for k, v in sorted(query.items()))
        request = "\n".join([method, path, asked, f"host:{urlsplit(self.endpoint).netloc}", "", "host", "UNSIGNED-PAYLOAD"])
        signature = f"AWS4{self._secret}".encode()
        for part in [*scope.split("/"), f"AWS4-HMAC-SHA256\n{now}\n{scope}\n{hashlib.sha256(request.encode()).hexdigest()}"]:
            signature = hmac.digest(signature, part.encode(), "sha256")
        return f"{path}?{asked}&X-Amz-Signature={signature.hex()}"

    def request(self, method, name="", body=None, **query):
        asked = urllib.request.Request(self.endpoint + self.signed(method, name, **query), body, method=method)
        with urllib.request.urlopen(asked, timeout=TIMEOUT) as answer:
            return answer.read()

    def names(self, most=100):
        """The names of some objects, at most so many (1000 is the limit)."""
        found = ElementTree.fromstring(self.request("GET", **{"list-type": "2", "max-keys": str(most)}))
        return [key.text for key in found.iterfind("{*}Contents/{*}Key")]

    def delete(self, names):
        """Delete at most 1000 objects."""
        listed = ElementTree.Element("Delete")
        for name in names:
            ElementTree.SubElement(ElementTree.SubElement(listed, "Object"), "Key").text = name
        self.request("POST", body=ElementTree.tostring(listed), delete="")
