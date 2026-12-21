import base64

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Create the VAPID key pair needed for push notifications (run once; keep the private key secret)."

    def handle(self, *args, **opts):
        key = ec.generate_private_key(ec.SECP256R1())
        raw_pub = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        pub = base64.urlsafe_b64encode(raw_pub).rstrip(b"=").decode()
        raw_priv = key.private_numbers().private_value.to_bytes(32, "big")
        priv = base64.urlsafe_b64encode(raw_priv).rstrip(b"=").decode()
        self.stdout.write("Add these two lines to your .env file (PythonAnywhere: the WSGI file / environment), then reload the web app:\n")
        self.stdout.write(f"VAPID_PUBLIC_KEY={pub}")
        self.stdout.write(f"VAPID_PRIVATE_KEY={priv}")