# Release template rendered with dev/render-installers.py.
class Couchmix < Formula
  desc "Cross-platform game SDK, CLI, and browser simulator for TV consoles"
  homepage "https://github.com/@COUCHMIX_REPOSITORY@"
  url "https://github.com/@COUCHMIX_REPOSITORY@/releases/download/@COUCHMIX_TAG@/couchmix.pyz", using: :nounzip
  version "@COUCHMIX_VERSION@"
  sha256 "@COUCHMIX_SHA256@"

  depends_on "python@3.13"

  def install
    libexec.install "couchmix.pyz"
    (bin/"couchmix").write <<~SH
      #!/bin/sh
      COUCHMIX_APP="#{libexec}/couchmix.pyz"
      exec "#{Formula["python@3.13"].opt_bin}/python3.13" -I "$COUCHMIX_APP" "$@"
    SH
    chmod 0755, bin/"couchmix"
  end

  test do
    assert_match "usage:", shell_output("#{bin}/couchmix --help")
    system bin/"couchmix", "new", testpath/"demo"
    assert_path_exists testpath/"demo/manifest.json"
  end
end
