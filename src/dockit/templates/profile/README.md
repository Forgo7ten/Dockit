# {{title}} ({{profile_id}})

Custom Dockit container environment mapping `${DOCKIT_PROJECT_DIR}` to `/data/workspace` (with `~/workspace -> /data/workspace` symlink) as non-root user `orz` (overridable at build time via `DOCKIT_USER`).

## Local Trial & Validation

```bash
dockit profile validate ./profiles/{{profile_id}}
dockit --profile-dir ./profiles/{{profile_id}} shell --rebuild
```

## Usage After Installing Repository

```bash
dockit -p {{profile_id}}
dockit -n exp1 -p {{profile_id}}
dockit -g -p {{profile_id}}
dockit -gn exp1 -p {{profile_id}}
dockit workspace -g -p {{profile_id}} --ensure
```
