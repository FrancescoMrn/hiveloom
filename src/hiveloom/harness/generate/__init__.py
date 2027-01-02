"""Generation: a strong model drives the construction API to build a harness."""

from hiveloom.harness.generate.generator import generate as generate_harness
from hiveloom.harness.generate.llm import FakeStrongModel, StrongModel

__all__ = ["FakeStrongModel", "StrongModel", "generate_harness"]
