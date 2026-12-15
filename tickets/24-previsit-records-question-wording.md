id: 24
title: previsit draft folds model issues into the service-records question
release: 0.1
status: done (2026-12-14, on branch slice-28-21-22-24)
depends_on: none

## Scope
Found on an SUV's intake (2026-12-12). `previsit draft` (`purchase/previsit.py`, about line 189) writes:
"Do you have service records? Especially the CVT transmission and the vibration when accelerating." A symptom
("the vibration when accelerating") isn't a service record, and the sentence reads oddly to a seller.

Name only areas that have service history ("Especially for the CVT transmission"), or turn symptom issues into a
separate question ("Have you noticed any vibration when accelerating?"). Area names may need a plain "kind"
(part vs symptom) in the model issue, or reuse `seller_question`.

## Done when
A fixture with one part issue and one symptom issue drafts a records line that names only the part, and the
symptom asked as its own plain question; the message stays under the current length limit.
