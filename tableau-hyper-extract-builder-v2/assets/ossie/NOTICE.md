# Bundled Apache Ossie schema

`ossie-schema.json` is the JSON Schema of the Apache Ossie (incubating) semantic model
specification, version `0.3.0.dev0`, copied unchanged from
https://github.com/apache/ossie (`core-spec/ossie-schema.json`).

Apache Ossie (incubating)
Copyright 2026 The Apache Software Foundation

This product includes software developed at
The Apache Software Foundation (http://www.apache.org/).

Licensed under the Apache License, Version 2.0: http://www.apache.org/licenses/LICENSE-2.0

`scripts/validate_semantic_model.py` checks a model against this schema plus its own reference
checks. When the specification moves to a new version, replace this file with the new
`core-spec/ossie-schema.json` and pass the matching `--ossie-version` to `build_semantic_layer.py`.
The full official validator (`validation/validate.py` in the Ossie repository) can be run as well
with `--official <path to validate.py>`.
