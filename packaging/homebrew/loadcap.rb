# Homebrew formula for loadcap, ready for a tap (e.g. a repository named homebrew-tap).
#
# The release workflow (.github/workflows/release.yml) fills in __VERSION__ and __SHA256__ from the
# sdist it attaches to the GitHub release and uploads the result as the `homebrew-formula` artifact.
# TODO(maintainers): copy that artifact into the tap repository on each release.
class Loadcap < Formula
  desc "Local compute governor for parallel AI coding agents and heavy dev builds"
  homepage "https://github.com/Ibrahem-al/loadcap"
  url "https://github.com/Ibrahem-al/loadcap/releases/download/v__VERSION__/loadcap-__VERSION__.tar.gz"
  sha256 "__SHA256__"
  license "Apache-2.0"

  depends_on "python@3.12"

  def install
    python = Formula["python@3.12"].opt_bin/"python3.12"
    system python, "-m", "venv", libexec
    # dependencies come from PyPI (fastapi, uvicorn, psutil); the sdist already contains the built dashboard
    system libexec/"bin/pip", "install", "--no-cache-dir", buildpath
    bin.install_symlink libexec/"bin/loadcap"
    bin.install_symlink libexec/"bin/loadcap-coordinator"
  end

  def caveats
    <<~EOS
      Set up the background coordinator (a launchd user agent; no root) and see how to
      hook up your coding agents:
        loadcap init
      Remove it again with:
        loadcap uninstall
    EOS
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/loadcap --version")
    ENV["LOADCAP_HOME"] = testpath/"home"
    ENV["LOADCAP_PORT"] = "7861"
    assert_match "ok", shell_output("#{bin}/loadcap run --cpu 1 --ram 0.5 -- /bin/echo ok")
  ensure
    system bin/"loadcap", "shutdown"
  end
end
