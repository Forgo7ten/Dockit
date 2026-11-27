# Ubuntu (general/ubuntu)

Custom Dockit container environment mapping `${DOCKIT_PROJECT_DIR}` to `/data/workspace` (with `~/workspace -> /data/workspace` symlink) as non-root user `orz` (overridable at build time via `DOCKIT_USER`).

## Local Trial & Validation

```bash
dockit profile validate ./profiles/general/ubuntu
dockit --profile-dir ./profiles/general/ubuntu shell --rebuild
```

## Usage After Installing Repository

```bash
dockit -p general/ubuntu
dockit -n exp1 -p general/ubuntu
dockit -g -p general/ubuntu
dockit -gn exp1 -p general/ubuntu
dockit workspace -g -p general/ubuntu --ensure
```
