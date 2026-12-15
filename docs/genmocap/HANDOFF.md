# BookAdaptor — Generative Motion Capture (GenMoCap)

## Vision and scope
Adapt classic public-domain literature into visually consistent animated films. Construct persistent, high-detail Blender worlds with reusable characters, rigs, environments, props, materials and lighting. Use MiniMax image-to-video as a synthetic performance generator, not the final renderer. Recover motion from generated video, apply it to existing Blender objects, and render from arbitrary cameras. Preserve solved world state between clips. Verify public-domain status for the selected edition and jurisdiction.

## Requirements and targets
- Preserve canonical asset identity, geometry, appearance and object relationships across shots.
- Support skeletal, rigid, mechanical and eventually deformable motion; hands, faces and contact constraints are important.
- Maintain editable animation and reproducible, versioned scene states.
- Start each generated performance from a fresh canonical Blender render, not the previous generated video frame.
- Retain the current production pipeline until the experimental replacement passes acceptance tests.
- Target comparable visual quality to the existing method, assessed against representative baseline outputs.
- Target no more than 120 minutes of automated production per finished minute for subsequent stories with established assets (30–40 minutes in 60–80 hours). Record asset preparation and manual intervention separately. This is a target, not a measured result.
- Reuse historical sets, standardized rigs, wardrobes, props and animation libraries across stories.

## Proposed architecture (subject to audit)
Literature / existing Director -> semantic action and shot specification -> canonical world state -> Blender reference render and metadata -> MiniMax video -> motion extraction -> scene-aware fitting and retargeting -> contact/physics correction -> Blender animation -> QA -> commit world state -> final render / audio / assembly.

BookAdaptor should provisionally own semantic state; Blender owns executable scene geometry and animation. Use stable entity IDs and versioned asset references. Export RGB, camera intrinsics/extrinsics, depth, object masks, normals, initial bone/object transforms and visible surface correspondences where practical. Keep metadata local; send the required image and prompt to MiniMax.

Investigate existing motion recovery tools before choosing dependencies: GVHMR/WHAM (body), HaMeR (hands), MediaPipe (face), SAM 2/CoTracker (segmentation/tracking), FoundationPose (rigid objects), Depth Anything V2 (relative depth). Verify availability, licenses, hardware needs and compatibility; none is mandated or validated. Consider known-geometry projection fitting and differentiable rendering only when simpler solvers fail. Monocular motion is underdetermined; use initial state, constraints, temporal consistency and confidence estimates. Generated motion may be impossible or inconsistent; reject or repair rather than deform canonical assets to match hallucinations.

## Milestones and gates
| ID | Deliverable | Acceptance evidence |
|---|---|---|
| M00 | Read-only repository audit and implementation plan | Map existing components, interfaces, tests, infrastructure, baseline and gaps; identify smallest next task |
| M01 | Blender bridge | Headless load, manipulate, save and render a fixture scene reproducibly |
| M02 | Reference metadata | Export aligned camera, depth, masks and transforms; verify projection against known points |
| M03 | MiniMax adapter | Generate/retrieve a short clip from a render; log parameters, latency, cost and errors; mock external calls in tests |
| M04 | Rigid motion | Recover known cube trajectory from synthetic ground truth; then test generated video |
| M05 | Body motion | Retarget a wave and walk to a canonical rig; assess joint error, foot sliding and temporal stability |
| M06 | Hands and face | Recover usable finger articulation and expressions; document failure cases |
| M07 | Contact | Pick up a cup, move it and set it down without obvious penetration or floating; establish/release constraints |
| M08 | Novel view | Render the cup performance from original and 90-degree-offset cameras; inspect plausibility and compare to baseline |
| M09 | Continuity | Chain three performances with persisted object identity, transforms and contact state; reject bad states |
| M10 | Director integration | Execute structured actions through existing orchestration without breaking legacy workflow |
| M11 | Reuse | Save and retarget an animation and reuse an environment in a second scene |
| M12 | Story pilot | Produce a short coherent adaptation with recorded retries, costs, manual intervention and timing |
| M13 | Throughput | Benchmark subsequent-story production against 120 min/min target; optimize measured bottlenecks |

M01–M08 form the feasibility track; prioritize a thin vertical slice over full implementations of each subsystem. Reorder or split milestones based on evidence. Initial feasibility timebox: two weeks, not a promise of completion. Earlier conversational estimates of 8–12 weeks to quality parity and 4–6 months to reliability are speculative and must be revised after benchmarks.

## Validation strategy
First use Blender-generated videos with exact ground truth to isolate reconstruction errors from generative-video errors. Then use MiniMax clips of the same actions. Start with fixed camera, short clips, visible actors/props and no cuts. Measure translation/rotation error, joint reprojection error, contact violations, foot sliding, jitter, novel-view plausibility, retries, GPU time, wall time, costs and manual correction. Define numerical thresholds after baseline measurements; do not invent successful results. A visually good original-camera match alone is insufficient. Compare final Blender renders to current BookAdaptor output for representative scenes.

## Working protocol
Use existing repo conventions; propose docs/genmocap/{VISION,ARCHITECTURE,REQUIREMENTS,ROADMAP,BENCHMARKS,DECISIONS,STATUS}.md or equivalent. Preserve existing AGENTS.md instructions; add scoped guidance only with approval. Each task must identify objective, dependencies, in/out of scope, interfaces, tests, acceptance criteria, evidence, risks and next step. Work on one approved task at a time. Keep changes small, reversible and tested; isolate experimental code. Never commit secrets or large generated assets to Git. Record tool/model versions, asset hashes, seeds where available, and reproduction commands. Do not incur unapproved paid API costs or download large models without approval. Update status and decisions after each task. Stop at failed acceptance gates and report options rather than silently broadening scope. Do not commit or push unless authorized by the user's workflow.

## Initial Codex instruction
Read this handoff and the repository's existing instructions. Perform M00 only. Inspect the actual codebase and identify integration points, existing functionality, constraints and gaps. Propose a dependency-aware roadmap with small independently testable tasks, acceptance criteria, risks and estimates. Separate verified facts from hypotheses. Identify a minimal feasibility experiment using a known Blender scene and a character picking up a cup, including novel-view validation. Produce planning documentation for review; do not implement the new pipeline, modify production code, install dependencies or call paid APIs yet. Report any conflicts with this handoff and recommend the first implementation task. Stop for approval.
