# Homebrew formula for loadcap, published in the tap Ibrahem-al/homebrew-tap.
#
# packaging/homebrew/loadcap.rb in the loadcap repository is the template. The release workflow fills in
# the version and the sdist checksum and attaches the result to the GitHub release as loadcap.rb; the tap
# picks it up from there. When the dependencies in pyproject.toml change, refresh the resources with
# `brew update-python-resources`.
class Loadcap < Formula
  include Language::Python::Virtualenv

  desc "Local compute governor for parallel AI coding agents and heavy dev builds"
  homepage "https://github.com/Ibrahem-al/loadcap"
  url "https://github.com/Ibrahem-al/loadcap/releases/download/v0.1.0/loadcap-0.1.0.tar.gz"
  sha256 "5d074c0a534f010433d21fdab422c72785b3bb7b5e879f08d357a1d9ad520b96"
  license "Apache-2.0"

  depends_on "pydantic" => :no_linkage # bottled, so users do not need Rust to build pydantic-core
  depends_on "python@3.14"

  pypi_packages exclude_packages: "pydantic"

  resource "annotated-doc" do
    url "https://files.pythonhosted.org/packages/0b/7d/bdbf3062e5dae31da8b3de1e3269110beb93d268df4a7f6d22b167c6cee0/annotated_doc-0.0.7.tar.gz"
    sha256 "0a30ef8f5322a4173720ae6712dc9a5e58f5a19868f3f167b4b5778db066c2b5"
  end

  resource "anyio" do
    url "https://files.pythonhosted.org/packages/a1/98/7e457a3b014976887a050561955c0b76e1e7e2d6e27b78ecef2ef80518f2/anyio-4.16.0.tar.gz"
    sha256 "59bb03251907983d1603d27c3087ddb1e93299ea2163adcdba37899a4fb12ffb"
  end

  resource "click" do
    url "https://files.pythonhosted.org/packages/45/37/edbf1b0707709013c0cf2e8317e03d97ed29bf4cac709fe328904ae92a38/click-8.5.1.tar.gz"
    sha256 "9bbfada76703fd1d784b83eea012e3e8c6a001a876543ef104fa56aaaeb072b4"
  end

  resource "fastapi" do
    url "https://files.pythonhosted.org/packages/22/6c/d99381b3fdd5762e1bde4242d4a1e104be4c5914f0f1d2acd841febc50ab/fastapi-0.168.4.tar.gz"
    sha256 "20f79c987662b83fffef28c71b4893335f5019638e05ab99d9da7c836bed107a"
  end

  resource "h11" do
    url "https://files.pythonhosted.org/packages/01/ee/02a2c011bdab74c6fb3c75474d40b3052059d95df7e73351460c8588d963/h11-0.16.0.tar.gz"
    sha256 "4e35b956cf45792e4caa5885e69fba00bdbc6ffafbfa020300e549b208ee5ff1"
  end

  resource "idna" do
    url "https://files.pythonhosted.org/packages/f4/93/83426e4c44739bb1a111a50d9bbb4a6153da9626b0a662a5abf646d95a02/idna-3.22.tar.gz"
    sha256 "136575f565152762663bf6bd8c7f11b78fc2e31c9b7bc2305c5a7bc61b7788ed"
  end

  resource "opentelemetry-api" do
    url "https://files.pythonhosted.org/packages/ce/34/4c10355ecd42186c1b6585ec1bb8515e7ea2b62aa271664feb60f723e9e1/opentelemetry_api-1.46.2.tar.gz"
    sha256 "8d740299afccbd592fce4e3b37cb48f5f4719ed1ace5415b6e5db9654725ad16"
  end

  resource "psutil" do
    url "https://files.pythonhosted.org/packages/aa/c6/d1ddf4abb55e93cebc4f2ed8b5d6dbad109ecb8d63748dd2b20ab5e57ebe/psutil-7.2.2.tar.gz"
    sha256 "0746f5f8d406af344fd547f1c8daa5f5c33dbc293bb8d6a16d80b4bb88f59372"
  end

  resource "starlette" do
    url "https://files.pythonhosted.org/packages/91/87/250059077b15ef8892c054aa12a5cf4c7dc9e546c5d91bc07ccfb04c6e56/starlette-1.11.2.tar.gz"
    sha256 "1b1fea89bb142be4c71d5f5570ad4f113a418c5909c5bb351a69a041a4cd89dc"
  end

  resource "uvicorn" do
    url "https://files.pythonhosted.org/packages/2c/8f/89bff6f7703a2663a234374ee3ae9ec6b99815cb4cfbec2b9f78f781b749/uvicorn-0.58.0.tar.gz"
    sha256 "fa388b2da85283ab6fe2d656cff2c5e067c510b10db907ef71b5903deca4c62f"
  end

  def install
    virtualenv_install_with_resources
    # The launchd agent / systemd unit that `loadcap init` writes records this interpreter. The opt path
    # stays valid after `brew upgrade`; the versioned Cellar path does not.
    inreplace [libexec/"bin/loadcap", libexec/"bin/loadcap-coordinator"],
              libexec/"bin/python", opt_libexec/"bin/python"
  end

  def caveats
    <<~EOS
      Set up the background coordinator (a launchd user agent or systemd user unit; no root)
      and see how to hook up your coding agents:
        loadcap init
      After `brew upgrade`, run `loadcap init` again to restart it on the new version.
      Before `brew uninstall loadcap`, remove the service:
        loadcap uninstall
    EOS
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/loadcap --version")

    ENV["LOADCAP_HOME"] = testpath/"home"
    ENV["LOADCAP_PORT"] = free_port.to_s
    begin
      output = shell_output("#{bin}/loadcap run --cpu 1 --ram 0.5 -- /bin/echo leased 2>&1")
      assert_match "leased", output
      # `run` still runs the command when no coordinator comes up, so check that one did
      refute_match "coordinator unavailable", output
      assert_match "Machine:", shell_output("#{bin}/loadcap status")
    ensure
      system bin/"loadcap", "shutdown"
    end
  end
end
