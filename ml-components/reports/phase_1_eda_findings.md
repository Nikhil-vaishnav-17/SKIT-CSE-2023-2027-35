# Phase 1 EDA Findings & M1 Readiness Note

**Status:** Pending real data capture (pilot class + consented sections)  
**Updated:** 2026-12-24  

> Populate each section below after running `main.py validate`, `main.py preprocess`, and the three notebooks under `notebooks/eda/`. Do not include student names or face images in this file.

---

## 1. Dataset Inventory Summary (`01_dataset_inventory_and_quality.ipynb`)

| Metric | Enrollment | Classroom | Notes |
| --- | --- | --- | --- |
| Valid images | _TBD_ | _TBD_ | |
| Students / Sections / Sessions | _TBD_ | _TBD_ | Target: 8 sections × 5 sessions |
| Median resolution (W × H) | _TBD_ | _TBD_ | App-uploaded full-res JPEG |
| Images with non-1 EXIF orientation | _TBD_ | _TBD_ | Corrected during preprocessing |
| Images with GPS EXIF present | _TBD_ | _TBD_ | Stripped during preprocessing |
| Exact duplicates removed | _TBD_ | _TBD_ | SHA-256 deduplication |
| Near-duplicate pairs flagged | _TBD_ | _TBD_ | dHash threshold in `params.yaml` |

---

## 2. Face Size & Quality Distribution (`02_face_size_and_quality_distribution.ipynb`)

* **Faces per classroom photo (median / p90 / max):** _TBD_
* **Back-row face height (median / p10 px):** _TBD_
* **Share of back-row faces < 40 px in a 70-student room:** _TBD_
* **Photos per session decision (is 1 photo enough?):** _TBD_
* **Condition tag counts:** `head_covering`: _TBD_, `glasses`: _TBD_, `mask`: _TBD_, `low_light`: _TBD_, `backlit`: _TBD_.

---

## 3. Enrollment vs Classroom Gap & Leakage Checks (`03_enrollment_vs_classroom_gap.ipynb`)

| Quality Metric (Median) | Enrollment | Classroom | Gap Observation |
| --- | --- | --- | --- |
| Blur score (Laplacian var) | _TBD_ | _TBD_ | |
| Brightness (0–255) | _TBD_ | _TBD_ | |
| Contrast (std dev) | _TBD_ | _TBD_ | |

* **Session overlap (`validation` ∩ `test`):** _Must be 0_
* **Hash overlap (`enrollment` ∩ `classroom`):** _Must be 0_

---

## 4. Parameter Updates Sent to `config/params.yaml`

* `data.min_width` / `data.min_height`: _current defaults `320` / `240` (confirm after app upload test)_
* `detection.min_face_size`: _current default `24` (update from back-row distribution)_
* `detection.enable_tiling`: _current default `true` (confirm in Phase 2)_
* `data.val_split_ratio`: _current default `0.50` (confirm session balance)_

---

## 5. Milestone M1 Exit Checklist

- [x] Validation component & CLI (`main.py validate`) implemented and unit-tested
- [x] Preprocessing & session-based split manifest generator (`main.py preprocess`) implemented and unit-tested
- [x] Student erasure & deletion tombstone log (`main.py remove-student`) implemented and unit-tested
- [x] EDA notebooks created under `notebooks/eda/` (outputs stripped, no faces)
- [x] Labeling & capture guide documented (`reports/phase_1_data_and_labeling_guide.md`)
- [ ] Adult pilot class photographed via app upload path
- [ ] Consent collected for participating sections (with parental consent for any minors)
- [ ] Self-hosted CVAT / Label Studio active and labeling under way
- [ ] Written EDA findings populated with real pilot/section numbers
