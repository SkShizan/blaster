import io
from utils import safe_decode

class MockFile:
    def __init__(self, content):
        self.stream = io.BytesIO(content)

# Test case: Invalid UTF-8 (Latin-1 with non-breaking space 0xa0)
# 0xa0 is non-breaking space in Latin-1, but invalid start byte in UTF-8
bad_content = b"email,password,host\nuser@example.com,pass,\xa0smtp.example.com"

print("Testing safe_decode with invalid UTF-8 (Latin-1)...")
try:
    mock_file = MockFile(bad_content)
    decoded = safe_decode(mock_file)
    print("SUCCESS: Decoded content:")
    print(decoded)
except Exception as e:
    print(f"FAILED: {e}")
