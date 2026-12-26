from project import Project

SAMPLE = Project(
    name="Example", prefix="EXAMPLE", repo="org/example", domain="https://example.org",
    bucket="example-updates", identity="Developer ID Application: Example", bundle_id="org.example.App",
    account="example", public_key="test-public-key", credentials_dir="~/Library/Application Support/Release",
    marker="example-enabled", setup=["make", "setup"], build=["make", "distribution"],
)
