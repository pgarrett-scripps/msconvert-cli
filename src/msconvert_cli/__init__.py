"""msconvert-cli: Python wrapper for ProteoWizard msconvert with Docker support."""

__version__ = "1.2.0"

from .converter import SimplePWizConverter
from .models import ConversionOutput, ConversionReport
from .presets import PresetConfig
from .validators import OutputValidationError, validate_mgf, validate_mzml, validate_nonempty, validate_output

__all__ = [
    "ConversionOutput",
    "ConversionReport",
    "OutputValidationError",
    "PresetConfig",
    "SimplePWizConverter",
    "__version__",
    "validate_mgf",
    "validate_mzml",
    "validate_nonempty",
    "validate_output",
]
