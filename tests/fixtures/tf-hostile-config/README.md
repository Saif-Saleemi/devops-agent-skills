# Hostile scanner configuration (test fixture)

Used by `tests/test_run_tf_scanners.py`. The `.tflint.hcl`, the plugins
in `.tflint.d/plugins/`, the `.checkov.yaml` and `checks/` try to make
the scanners load code from this folder or skip checks. The plugins and
the check only create a marker file. The test copies this folder, runs
`run_tf_scanners.py` with the real tools, and checks that no marker
appears and that the skipped rules still fire.
