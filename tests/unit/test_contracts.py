import json

import pytest
from pydantic import ValidationError

from shared.contracts.extraction import CanonicalForm, empty_form, leaf_paths

README_SCHEMA = json.loads("""
{"lastName":"","firstName":"","idNumber":"","gender":"","dateOfBirth":{"day":"","month":"","year":""},
 "address":{"street":"","houseNumber":"","entrance":"","apartment":"","city":"","postalCode":"","poBox":""},
 "landlinePhone":"","mobilePhone":"","jobType":"","dateOfInjury":{"day":"","month":"","year":""},
 "timeOfInjury":"","accidentLocation":"","accidentAddress":"","accidentDescription":"","injuredBodyPart":"",
 "signature":"","formFillingDate":{"day":"","month":"","year":""},
 "formReceiptDateAtClinic":{"day":"","month":"","year":""},
 "medicalInstitutionFields":{"healthFundMember":"","natureOfAccident":"","medicalDiagnoses":""}}
""")


def test_canonical_schema_equals_readme_exactly_including_order():
    assert empty_form() == README_SCHEMA
    assert json.dumps(empty_form()) == json.dumps(README_SCHEMA)  # key order too
    assert len(leaf_paths()) == 35


def test_canonical_rejects_extra_keys_and_non_strings():
    with pytest.raises(ValidationError):
        CanonicalForm.model_validate({**README_SCHEMA, "confidence": "high"})
    with pytest.raises(ValidationError):
        CanonicalForm.model_validate({**README_SCHEMA, "idNumber": 12345})
    with pytest.raises(ValidationError):
        CanonicalForm.model_validate({**README_SCHEMA, "address": {**README_SCHEMA["address"], "zip": ""}})
