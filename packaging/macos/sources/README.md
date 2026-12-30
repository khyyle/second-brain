# Second Brain for macOS: third-party sources

For the app version and build see `second-brain/pyproject.toml`. Run `shasum -a 256 -c SHA256SUMS` here to check the extracted files. `inputs.txt` lists the upstream downloads and their hashes. The source archives retain their own licenses. The files under `second-brain/` are the MIT-licensed packaging references, not the full application. The components come without warranty.

## Git 2.56.1 (GPLv2)

See `licenses/git/COPYING` and `licenses/native/Git.txt`. In `git/`, unpack `git-build-*.tar.gz` for Astral’s recipe. From that checkout, `docker build -o dist .` builds the release assets on Linux x86-64. For the Mac target alone, see `src/build-local.py` for prerequisites, then run `python3.15 src/build-local.py macos-arm64` in a fresh workspace. These scripts download toolchains and SDKs; use only those you are authorized to use. To supply the original Git and PCRE2 inputs from this archive, first run:

```sh
mkdir -p build/downloads
cp ../git-2.56.1.tar.xz build/downloads/f0b0bf89264b9bd2-git-2.56.1.tar.xz
cp ../pcre2-10.49.tar.bz2 build/downloads/53c156e1ba416a20-pcre2-10.49.tar.bz2
```

`src/build-cross.py` changes Darwin executable lookup to follow symlinks and runs Git’s build and install targets. **Do not patch the recipe inputs.** To inspect the change separately, extract `git/git-2.56.1.tar.xz` here and run `(cd git-2.56.1 && patch -p1 < ../astral-darwin.patch)`. The patch includes a dated notice in addition to Astral’s edit. The Git sources include LibXDiff. The Rust library sources and Zig runtime subset accompany the recipe; `licenses/native/Rust.txt` includes library credits. The Astral repository’s Git logo adapts Jason Long’s artwork under [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/).

Find `bin/git` in the resulting `dist/git-2.56.1-macos-arm64.tar.zst`. Second Brain stages the wheel’s executable at `Contents/MacOS/git` and signs it ad hoc. See `second-brain/packaging/macos/` for the staging and installation scripts.

## Shared libraries

See `licenses/native/Components.txt` for the LGPL terms. You may modify the libraries for your own use and reverse engineer for debugging those modifications. The following are build references, not a guarantee of byte-identical output.

- **FFmpeg 9.0.2 (OpenCV):** Use the supplied source and `ffmpeg-configuration.txt` with a local prefix, then `make` and `make install`. Install development headers for dav1d, libvpx and OpenSSL. Do not build `ffmpeg.rb` unchanged: `generate_ffmpeg_formula` in `travis_config.sh` removes the GPL options. See `build_wheels_macos.yml` for the wheel process.
- **GEOS 3.13.1 (Shapely):** Use the local GEOS archive rather than the download in `install_geos.sh`. Configure CMake with `-DBUILD_TESTING=OFF -DCMAKE_BUILD_TYPE=Release -DCMAKE_OSX_ARCHITECTURES=arm64 -DCMAKE_OSX_DEPLOYMENT_TARGET=15.0`, build and install to a private prefix. Replace both GEOS libraries together.
- **GCC 13.4.0 (SciPy):** `gcc@13.rb` gives the build dependencies, configuration and Darwin patch. Apply `gcc-13.4.0.diff` once with `patch -p1` at the GCC source root if building manually. `scipy-wheels.yml` uses preinstalled gfortran-13 for the Accelerate wheel. `libquadmath` is LGPL; `libgcc_s` and `libgfortran` carry the GCC Runtime Library Exception. See `COPYING.RUNTIME` in the GCC source.

Work on a writable **copy** of the app. Use ABI-compatible arm64 libraries targeting macOS 15 or earlier. The libraries are in `Contents/Frameworks/{cv2,shapely,scipy}/__dot__dylibs/` respectively. Match the original filenames, install names, relative loads and rpaths using `otool -L`, `otool -l` and `xcrun install_name_tool`. After replacement, run `codesign --force --sign -` on each changed library and then on the app copy. Check it with `codesign --verify --deep --strict "$APP"`, where `APP` points to the copy.

## MPL 2.0

`hf-xet/` contains the unmodified `colored` and `option-ext` sources as gzip-compressed `.crate` tar archives. Their checksums appear in the accompanying hf-xet source’s `Cargo.lock`. The shipped `certifi` and `tqdm` Python sources are already in the app under `Contents/Resources/`.
