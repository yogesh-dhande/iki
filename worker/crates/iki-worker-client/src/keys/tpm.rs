//! A TPM2 signing key, with its encrypted child blobs kept in the worker's private state.

use std::os::unix::fs::DirBuilderExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use ring::digest;

use super::{KeyError, random_id, trouble};

const DEVICE: &str = "/dev/tpmrm0";

pub(super) fn available() -> bool {
    Path::new(DEVICE).exists()
}

struct Scratch(PathBuf);

impl Scratch {
    fn new() -> Result<Self, KeyError> {
        let path = std::env::temp_dir().join(format!("iki-worker-tpm-{}", random_id()?));
        std::fs::DirBuilder::new()
            .mode(0o700)
            .create(&path)
            .map_err(|_| trouble("prepare"))?;
        Ok(Self(path))
    }

    fn command(&self, tool: &str, args: &[&str]) -> Result<(), KeyError> {
        let status = Command::new(tool)
            .args(["-T", "device:/dev/tpmrm0"])
            .args(args)
            .env("TPM2TOOLS_AUTOFLUSH", "yes")
            .current_dir(&self.0)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .map_err(|_| trouble("run the TPM2 provider for"))?;
        if !status.success() {
            return Err(trouble("use a TPM2 provider for"));
        }
        Ok(())
    }

    fn primary(&self) -> Result<(), KeyError> {
        self.command(
            "tpm2_createprimary",
            &["-C", "o", "-G", "ecc256", "-g", "sha256", "-c", "primary"],
        )
    }

    fn load(&self) -> Result<(), KeyError> {
        self.command(
            "tpm2_load",
            &[
                "-C", "primary", "-u", "public", "-r", "private", "-c", "child",
            ],
        )
    }

    fn read(&self, name: &str) -> Result<Vec<u8>, KeyError> {
        std::fs::read(self.0.join(name)).map_err(|_| trouble("read TPM2 material for"))
    }

    fn write(&self, name: &str, bytes: &[u8]) -> Result<(), KeyError> {
        std::fs::write(self.0.join(name), bytes).map_err(|_| trouble("prepare TPM2 material for"))
    }
}

impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

pub(super) struct Child {
    pub(super) public: String,
    pub(super) private: String,
    pub(super) point: Vec<u8>,
}

pub(super) fn create() -> Result<Child, KeyError> {
    let dir = Scratch::new()?;
    dir.primary()?;
    dir.command(
        "tpm2_create",
        &[
            "-C",
            "primary",
            "-G",
            "ecc256:ecdsa-sha256",
            "-g",
            "sha256",
            "-a",
            "fixedtpm|fixedparent|sensitivedataorigin|userwithauth|sign",
            "-u",
            "public",
            "-r",
            "private",
        ],
    )?;
    dir.load()?;
    dir.command(
        "tpm2_readpublic",
        &["-c", "child", "-f", "der", "-o", "spki"],
    )?;
    let spki = dir.read("spki")?;
    // SPKI for id-ecPublicKey and named curve prime256v1, with an uncompressed point.
    let prefix = [
        0x30, 0x59, 0x30, 0x13, 0x06, 0x07, 0x2a, 0x86, 0x48, 0xce, 0x3d, 0x02, 0x01, 0x06, 0x08,
        0x2a, 0x86, 0x48, 0xce, 0x3d, 0x03, 0x01, 0x07, 0x03, 0x42, 0x00,
    ];
    let point = spki
        .strip_prefix(prefix.as_slice())
        .ok_or_else(|| trouble("read the TPM2 public"))?;
    Ok(Child {
        public: URL_SAFE_NO_PAD.encode(dir.read("public")?),
        private: URL_SAFE_NO_PAD.encode(dir.read("private")?),
        point: point.to_vec(),
    })
}

pub(super) fn sign(public: &str, private: &str, statement: &[u8]) -> Result<Vec<u8>, KeyError> {
    let dir = Scratch::new()?;
    let decode = |blob| {
        URL_SAFE_NO_PAD
            .decode(blob)
            .map_err(|_| trouble("decode TPM2 material for"))
    };
    dir.write("public", &decode(public)?)?;
    dir.write("private", &decode(private)?)?;
    dir.primary()?;
    dir.load()?;
    dir.write(
        "digest",
        digest::digest(&digest::SHA256, statement).as_ref(),
    )?;
    dir.command(
        "tpm2_sign",
        &[
            "-c",
            "child",
            "-g",
            "sha256",
            "-s",
            "ecdsa",
            "-d",
            "-f",
            "tss",
            "-o",
            "signature",
            "digest",
        ],
    )?;
    fixed_signature(&dir.read("signature")?)
}

fn fixed_signature(marshaled: &[u8]) -> Result<Vec<u8>, KeyError> {
    // TPMT_SIGNATURE for TPM_ALG_ECDSA and TPM_ALG_SHA256.
    let mut encoded = marshaled
        .strip_prefix(&[0, 0x18, 0, 0x0b])
        .ok_or_else(|| trouble("read the TPM2 signature for"))?;
    let mut fixed = Vec::with_capacity(64);
    for _ in 0..2 {
        let [high, low, rest @ ..] = encoded else {
            return Err(trouble("read the TPM2 signature for"));
        };
        let length = usize::from(u16::from_be_bytes([*high, *low]));
        if length == 0 || length > 32 || rest.len() < length {
            return Err(trouble("read the TPM2 signature for"));
        }
        fixed.resize(fixed.len() + 32 - length, 0);
        fixed.extend_from_slice(&rest[..length]);
        encoded = &rest[length..];
    }
    if !encoded.is_empty() {
        return Err(trouble("read the TPM2 signature for"));
    }
    Ok(fixed)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    #[allow(clippy::unwrap_used)]
    fn tpm_signature_uses_two_fixed_width_coordinates_for_jose() {
        let signature = fixed_signature(&[0, 0x18, 0, 0x0b, 0, 1, 0xfe, 0, 2, 0x10, 0x20]).unwrap();
        assert_eq!(signature.len(), 64);
        assert_eq!(signature[31], 0xfe);
        assert_eq!(&signature[62..], &[0x10, 0x20]);
        assert!(fixed_signature(&[0, 0x18, 0, 0x0b, 0, 33, 1]).is_err());
    }
}
