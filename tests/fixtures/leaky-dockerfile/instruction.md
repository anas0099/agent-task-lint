# Checksum a release payload

The file `/app/data/payload.txt` is a release manifest. Compute its SHA-256
checksum over the exact bytes of the file and write the lowercase hexadecimal
digest, followed by a single newline, to `/app/checksum.txt`. Do not change the
payload file. Any tool available in the image may be used.
