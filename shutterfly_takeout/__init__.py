"""Save a whole Shutterfly Photos library to your own disk. How it works: docs/how-it-works.md."""
import warnings

__version__ = "1.0.0"

# The Python that ships with macOS triggers this on every run. Connections still work and are still verified.
warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL")
