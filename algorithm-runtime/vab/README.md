# VaB Algorithm Adapter

This directory integrates the external VaB project with the platform Python executor.

The VaB source, datasets, checkpoints, and visualization outputs remain outside this
repository. Set `VAB_ROOT` to the VaB project root:

```powershell
$env:VAB_ROOT='F:\Study\postgraduate\1下\VB backdoor defence\VaB-main'
```

Supported paths use the `vab://pre-defense/` prefix:

| Suffix | External source | Algorithm-specific parameters |
| --- | --- | --- |
| `ldd` | `LDD.py` | `num_epochs`, `lr_poison`, `r`, `alpha1`, `alpha2` |
| `abl` | `VS_ABL.py` | `tuning_epochs` |
| `dcm` | `VS_DCM.py` | `tuning_epochs` |
| `mi-dcm` | `VS_MI_DCM.py` | `tuning_epochs` |
| `meta-sift` | `VS_Meta_Sift.py` | `num_sifter`, `res_epochs`, `warmup_epochs` |
| `spectral-signature` | `VS_Spectral Signature.py` | `tuning_epochs` |
| `spectre` | `VS_Spectre.py` | `tuning_epochs` |
| `telltale` | `VS_Telltale.py` | `tuning_epochs` |

`VS_CT.py` was empty at integration time. It is not registered or executable.

`algorithm_entry.py` reads the platform request JSON, creates an AST-transformed
single-task script, and writes the standard result JSON consumed by
`PythonDefenseTaskExecutor`, the shared Java implementation of `DefenseTaskExecutor`.

The original VaB scripts iterate over fixed experimental settings. The adapter changes
only the generated task copy. It limits a platform task to one dataset, one trigger
type, and one poisoned-data proportion; it also stores logs and selected sample
indices in the task artifact directory. The result JSON also records the concrete
Python, PyTorch, NumPy, CUDA, GPU and key dependency versions used by that attempt.

The adapter shares process handling, locking, progress, and result reporting. Each
algorithm specification declares the source, accepted parameters, progress hook, and
selection variable. Add another specification for a compatible VaB script; implement
a separate adapter only for an incompatible execution or result contract. Keep the
Java allow-list and configuration policy, the Python specifications, and the SQL seed
in sync.

## Catalog Registration

Fresh installs use the existing database initializer. On an existing deployment,
an administrator can apply `sql/security_model_vab_seed.sql` directly to the intended
schema using the MySQL client. Leave `@vab_dataset_root` unset to register algorithms
without adding datasets. The seed only inserts missing entries and does not change
existing names, parameters, or enabled flags. A conflicting existing name or path is
left unchanged. No database reset is required.

## Runtime Requirements

- Python 3.9
- PyTorch with CUDA support
- A CUDA-capable GPU
- VaB datasets available below `VAB_ROOT\dataset`

The current local environment was checked with:

```text
torch=2.1.1+cu118
cuda=True
scipy=1.7.1
sklearn=0.24.2
Pillow=9.4.0
opencv=4.7.0
h5py=3.6.0
```

Do not install VaB's `requirements.txt` directly. It contains incompatible duplicate
pins collected from multiple experiments. Use a dedicated environment only if the
current verified environment changes.

## Preflight

```powershell
python algorithm-runtime\vab\algorithm_entry.py `
  --stage pre_defense `
  --request algorithm-runtime\vab\sample-request.json `
  --result $env:TEMP\vab-preflight-result.json `
  --validate-only
```

To validate all seven external entry points without training:

```powershell
$env:VAB_ADAPTER_SMOKE_ROOT = $env:VAB_ROOT
python -m unittest discover -s algorithm-runtime/vab/tests -v
```

This checks the real source files, local CIFAR-10 layout, CUDA availability, generated
script compilation, and import/argument-parser startup (`--help`). It does not run
training or verify defense quality.

## Important Notes

- For a task, select a validated CIFAR batch directory or GTSRB HDF5 resource.
  The platform resolves its runtime root. The new adapters require existing local
  CIFAR files with downloads disabled. For GTSRB, the selected file must be the
  same file as `VAB_ROOT/dataset/gtsrb_dataset.h5` because the legacy loader uses that
  fixed location.
- The selected indices are the retained clean subset used by the legacy scripts, not
  a generic "removed sample" list.
- The cleaned-dataset ZIP export remains LDD/CIFAR-10 only. Other algorithms report
  purity and retained indices without claiming raw-batch reconstruction support.
- `clean_purity` is an evaluation metric based on VaB's known poisoned indices. It is
  appropriate for controlled experiments, not unlabeled production data.
- A runtime lock serializes VaB tasks because the legacy scripts share the local GPU.
- Each task result contains a small dependency manifest for the runtime packages used
  by VaB. It improves experiment traceability but does not replace a pinned deployment
  lock file.
- LDD completed one local engineering verification run with CIFAR-10, SIG, batch size
  128, and 5 epochs. Its output is an implementation verification artifact, not a
  paper experiment conclusion.
