# Publish CLI Sweep on GitHub

1. Create an empty GitHub repository named `cli-sweep`. Use the repository URL in place of the example below.
2. From this directory, commit the staged files, add the remote, and push.

   ```sh
   git add .
   git commit -m "Initial CLI Sweep release"
   git remote add origin https://github.com/YOUR-ACCOUNT/cli-sweep.git
   git push -u origin main
   ```

3. In GitHub Actions, open the successful **Test and build** run and download the **cli-sweep-distributions** artifact. Unzip it to get the wheel, portable archive, and source distribution.
4. Download the five platform-specific binary artifact ZIPs. Extract each artifact and attach its uniquely named terminal installer as a release asset. Attach the Windows EXE installer from the **cli-sweep-windows-exe-installer** artifact. You can also attach the binary ZIPs for users who prefer a portable copy.
5. In GitHub Releases, draft a release with the tag `v0.1.0` targeting the tested commit. Attach the wheel, portable archive, and source distribution, then publish it.

Tests can run locally with `python -m unittest discover -s tests`. GitHub Actions checks installation and runs the tests on Linux, macOS, and Windows before building the distributions.

If you intend to allow others to modify or redistribute the project, add the license you choose before publishing.
