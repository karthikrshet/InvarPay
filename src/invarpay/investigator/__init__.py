"""
What happened to this payment, and what should be done?

    evidence   facts from the books, each with a number; texts of strangers are marked as such
    brain      a language model, or the built-in rules, writes a report
    grounding  every claim has to be found in the evidence it names, or the report is thrown away
    gate       the recommendation is checked against the rules for money
    person     what is left is a proposal, and somebody has to say yes

The model is the only part that can be fooled, and it cannot do anything.
"""

from invarpay.investigator.brains import Brain, brain_from
from invarpay.investigator.run import investigate

__all__ = ["Brain", "brain_from", "investigate"]
