# Phase 1 Data Layout, Consent & Labeling Guide

**Scope:** SmartKaksha ML Pipeline — Phase 1 (Data and EDA)  
**Privacy note:** All face data lives exclusively inside restricted, git-ignored `ml-components/data/`. Never commit images, student names, or notebook outputs containing faces.

---

## 1. Expected `data/raw/` Directory Layout

```text
ml-components/data/raw/
├── roster.csv                # Student IDs and section mapping exported from PostgreSQL (no names)
├── consent.csv               # Consent records linked by student_id
├── metadata.csv              # Optional: rel_path, condition_tags (semicolon-separated)
├── enrollment/
│   └── <student_id>/         # Exactly 5 in-app photos (JPEG or PNG)
│       ├── 01_frontal.jpg
│       ├── 02_left.jpg
│       ├── 03_right.jpg
│       ├── 04_chin_down.jpg
│       └── 05_frontal_alt_light.jpg
└── classroom/
    └── <section_id>/
        └── <session_id>/     # 1 to 3 overlapping landscape photos per session
            ├── photo_1.jpg
            └── photo_2.jpg
```

### CSV Schemas

* **`roster.csv`**
  * Required columns: `student_id,section_id`
  * Optional columns: `branch,status` (`active` or `inactive`)
* **`consent.csv`**
  * Required columns: `student_id,consent_status,evaluation_consent`
  * Recommended columns: `consent_id,attendance_consent,is_minor,parental_consent,recorded_at`
  * `consent_status`: `granted` | `withdrawn` | `pending`
  * Any student with `is_minor=true` **must** also have `parental_consent=true`.
* **`metadata.csv`** (optional)
  * Columns: `rel_path,condition_tags`
  * Allowed standard tags: `head_covering`, `glasses`, `mask`, `low_light`, `backlit` (separated by `;`).

---

## 2. Capture Checklist (Adult Pilot & Real Sections)

1. **Adult pilot class (weeks 1–2):** Capture consenting team members/volunteers through the **exact app upload path** (full-resolution JPEG, HEIC converted on device, no app-side resizing) so Phases 2–4 are unblocked immediately.
2. **Real sections:** Target **8 sections × 5 sessions each × 1–3 photos per session**, paired with manual attendance taken at the same time.
3. **Enrollment protocol:** 5 photos taken via app camera (never gallery upload): frontal, turned slightly left, turned slightly right, chin slightly down, and frontal in alternate light. Keep usual glasses on.
4. **Classroom capture:** Front of room, landscape orientation at head height, avoid bright window directly behind students. Take a 2nd/3rd overlapping photo when blur, too few faces, or small back-row faces are flagged.

---

## 3. One-Page Labeling Guide (Self-Hosted CVAT / Label Studio)

Pre-fill bounding boxes from the detector prototype once available; a human reviewer **must confirm every face** in every photo.

* **Face box bounds:** Tight box from forehead hairline (or edge of head covering) to bottom of chin, and ear to ear (excluding hair volume where possible).
* **Identity label:** Assign the opaque `student_id` from the session roster. Do **not** type student names into the labeling tool.
* **Heavy occlusion (>50% covered by hand, laptop, notebook, or another student):** Still draw the box if a face is clearly present; tag `occluded=true` so error analysis separates detection vs occlusion failures.
* **Teacher / staff / visitor:** Draw the box and label as `unknown_non_roster` (with `is_teacher=true` for the instructor). Never leave a real face unlabelled, or it becomes a false positive during detection evaluation.
* **Faces on posters, projections, slides, or laptop screens:** Do **not** label as students; tag as `is_poster=true` (or ignore per evaluation protocol, staying consistent across all sessions).
* **Row zone:** Tag each classroom face as `front`, `middle`, or `back` so `02_face_size_and_quality_distribution.ipynb` computes back-row face height distributions accurately.
* **Subgroup condition tags (for fairness/subgroup breakdown in Phase 5):** Mark `head_covering` (dupatta, hijab, turban), `glasses`, `mask`, `low_light`, `backlit`.
* **Session ground truth:** Record the contemporaneous manual attendance sheet keyed by `student_id` (`present` / `absent`) and `session_id`.

---

## 4. Running Phase 1 CLI Stages

Run from `ml-components/`:

```bash
# 1. Validate raw dataset layout, formats, resolution, duplicates, and consent
python3 main.py validate

# 2. Preprocess (EXIF orient, strip GPS/EXIF, dedup, full-res BGR copy) & write session-split manifests
python3 main.py preprocess

# 3. Erase a student's images & artifacts (DPDP withdrawal), log tombstone, rebuild manifests
python3 main.py remove-student --student-id <student_id> --reason withdrawal
```
