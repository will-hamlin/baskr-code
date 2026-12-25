# Publish a release

1. Create an empty public repository. In the source branch, update the clone URL in [README](../README.md) and the repository URL in [landing links](../frontend/user-platform/src/landing/links.ts). Check the derived install, licence, security and contributor links. Merge the reviewed changes into dev.
2. Confirm dev CI is green for the exact revision. Check the installer workflow separately and run it manually if path filters skipped it.
3. From the private repository root run `python scripts/make_public_snapshot.py --ref <ref> --out <dir>` with that revision and a directory that does not exist. The script archives tracked files without history. The private .publicignore excludes hosted database workflows, unfinished policy documents and notes on undecided features or unverified integrations. The script removes the exclusion list from the snapshot.
4. Read the removed paths and scan findings. Resolve findings on the source branch and rebuild into a fresh directory. Inspect the full snapshot and confirm `git rev-list --count HEAD` there reports one commit.
5. From the snapshot directory run `git remote add origin <public-repository-url>` and `git push -u origin main`.
6. Publish the landing page: build [the web client](../frontend/user-platform) and serve `dist` as a static site. [vercel.json](../frontend/user-platform/vercel.json) does this on Vercel. It needs no backend. Releases do not include a hosted service: each operator follows the [server guide](operating-server.md).
7. Install the server from the public checkout and run `python backend/scripts/check_prod_lockdown.py --url <server-address>` against it.
8. From the reviewed public checkout run `git tag v0.2.0` and `git push origin v0.2.0`. The tag must match `version` in `client/desktop/package.json` and `app_version` in `backend/app/config.py`, or the installer workflow stops.
