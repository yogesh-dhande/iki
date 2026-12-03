//! P-256 keys for worker registration, assertions, and `DPoP`.

use std::time::{SystemTime, UNIX_EPOCH};

use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use ring::{
    digest,
    rand::{SecureRandom, SystemRandom},
    signature::{ECDSA_P256_SHA256_FIXED_SIGNING, EcdsaKeyPair, KeyPair},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

const SERVICE: &str = "org.ikisci.worker";

/// A handle for a platform key, or a private software key under the service account.
#[derive(Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "store", rename_all = "snake_case")]
pub enum KeyLocation {
    /// A readable-only-by-the-worker state file on Linux.
    File {
        /// A base64url-encoded PKCS#8 P-256 key.
        pkcs8: String,
    },
    /// A macOS Keychain item protected by the worker account.
    Keychain {
        /// Name of the item.
        name: String,
    },
    /// Two hardware-wrapped TPM2 blobs and their public point in the worker's state.
    LinuxTpm {
        /// The TPM public blob.
        public: String,
        /// The TPM-encrypted private blob.
        private: String,
        /// The public key as a base64url-encoded point.
        point: String,
    },
    /// A non-exportable Windows TPM key.
    WindowsTpm {
        /// Identifier in the Platform Crypto Provider.
        name: String,
    },
    /// A software key wrapped by Windows DPAPI for this account.
    WindowsProtected {
        /// Base64url of the DPAPI data blob.
        protected: String,
    },
}

impl std::fmt::Debug for KeyLocation {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(match self {
            Self::File { .. } => "File",
            Self::Keychain { .. } => "Keychain",
            Self::WindowsTpm { .. } => "WindowsTpm",
            Self::LinuxTpm { .. } => "LinuxTpm",
            Self::WindowsProtected { .. } => "WindowsProtected",
        })
    }
}

impl KeyLocation {
    pub(crate) fn delete(&self) {
        match self {
            #[cfg(target_os = "macos")]
            Self::Keychain { name } => {
                let _ = security_framework::passwords::delete_generic_password(SERVICE, name);
            }
            #[cfg(windows)]
            Self::WindowsTpm { name } => {
                let _ = windows::delete(name);
            }
            _ => {}
        }
    }
}

/// An open P-256 key.
pub struct Key {
    signer: Signer,
    jwk: Value,
}

enum Signer {
    Software(EcdsaKeyPair),
    #[cfg(target_os = "linux")]
    LinuxTpm {
        public: String,
        private: String,
    },
    #[cfg(windows)]
    WindowsTpm(String),
}

#[derive(Debug)]
pub(crate) struct KeyError(pub String);

impl std::fmt::Display for KeyError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}

fn trouble(operation: &str) -> KeyError {
    KeyError(format!("Could not {operation} the worker key."))
}

pub(crate) fn random_id() -> Result<String, KeyError> {
    let mut bytes = [0; 24];
    SystemRandom::new()
        .fill(&mut bytes)
        .map_err(|_| trouble("generate"))?;
    Ok(URL_SAFE_NO_PAD.encode(bytes))
}

pub(crate) fn sha256(data: &[u8]) -> String {
    URL_SAFE_NO_PAD.encode(digest::digest(&digest::SHA256, data))
}

fn coordinates(public: &[u8]) -> Result<Value, KeyError> {
    let [4, point @ ..] = public else {
        return Err(trouble("read"));
    };
    if point.len() != 64 {
        return Err(trouble("read"));
    }
    Ok(json!({
        "crv": "P-256",
        "kty": "EC",
        "x": URL_SAFE_NO_PAD.encode(&point[..32]),
        "y": URL_SAFE_NO_PAD.encode(&point[32..]),
    }))
}

impl Key {
    fn from_pkcs8(pkcs8: &[u8]) -> Result<Self, KeyError> {
        let pair = EcdsaKeyPair::from_pkcs8(
            &ECDSA_P256_SHA256_FIXED_SIGNING,
            pkcs8,
            &SystemRandom::new(),
        )
        .map_err(|_| trouble("open"))?;
        let jwk = coordinates(pair.public_key().as_ref())?;
        Ok(Self {
            signer: Signer::Software(pair),
            jwk,
        })
    }

    pub(crate) fn generate(persistent: bool) -> Result<(KeyLocation, Self), KeyError> {
        #[cfg(target_os = "linux")]
        if persistent && tpm::available() {
            if let Ok(child) = tpm::create() {
                let jwk = coordinates(&child.point)?;
                return Ok((
                    KeyLocation::LinuxTpm {
                        public: child.public.clone(),
                        private: child.private.clone(),
                        point: URL_SAFE_NO_PAD.encode(child.point),
                    },
                    Self {
                        signer: Signer::LinuxTpm {
                            public: child.public,
                            private: child.private,
                        },
                        jwk,
                    },
                ));
            }
        }
        #[cfg(windows)]
        if persistent {
            let name = format!("IkiWorker-{}", random_id()?);
            if let Ok(point) = windows::create(&name) {
                let jwk = coordinates(&point)?;
                return Ok((
                    KeyLocation::WindowsTpm { name: name.clone() },
                    Self {
                        signer: Signer::WindowsTpm(name),
                        jwk,
                    },
                ));
            }
        }

        let pkcs8 =
            EcdsaKeyPair::generate_pkcs8(&ECDSA_P256_SHA256_FIXED_SIGNING, &SystemRandom::new())
                .map_err(|_| trouble("generate"))?;
        let key = Self::from_pkcs8(pkcs8.as_ref())?;
        #[cfg(target_os = "macos")]
        if persistent {
            let name = random_id()?;
            security_framework::passwords::set_generic_password(SERVICE, &name, pkcs8.as_ref())
                .map_err(|_| trouble("store in Keychain"))?;
            return Ok((KeyLocation::Keychain { name }, key));
        }
        #[cfg(windows)]
        if persistent {
            let protected = windows::protect(pkcs8.as_ref())?;
            return Ok((KeyLocation::WindowsProtected { protected }, key));
        }
        let _ = persistent;
        Ok((
            KeyLocation::File {
                pkcs8: URL_SAFE_NO_PAD.encode(pkcs8),
            },
            key,
        ))
    }

    pub(crate) fn open(location: &KeyLocation) -> Result<Self, KeyError> {
        match location {
            KeyLocation::File { pkcs8 } => Self::from_pkcs8(
                &URL_SAFE_NO_PAD
                    .decode(pkcs8)
                    .map_err(|_| trouble("decode"))?,
            ),
            KeyLocation::Keychain { name } => {
                #[cfg(target_os = "macos")]
                {
                    let pkcs8 = security_framework::passwords::get_generic_password(SERVICE, name)
                        .map_err(|_| trouble("retrieve from Keychain"))?;
                    Self::from_pkcs8(&pkcs8)
                }
                #[cfg(not(target_os = "macos"))]
                {
                    let _ = (SERVICE, name);
                    Err(trouble("open a macOS"))
                }
            }
            KeyLocation::LinuxTpm {
                public,
                private,
                point,
            } => {
                #[cfg(target_os = "linux")]
                {
                    let point = URL_SAFE_NO_PAD
                        .decode(point)
                        .map_err(|_| trouble("decode"))?;
                    let jwk = coordinates(&point)?;
                    Ok(Self {
                        signer: Signer::LinuxTpm {
                            public: public.clone(),
                            private: private.clone(),
                        },
                        jwk,
                    })
                }
                #[cfg(not(target_os = "linux"))]
                {
                    let _ = (public, private, point);
                    Err(trouble("open a Linux TPM2"))
                }
            }
            KeyLocation::WindowsTpm { name } => {
                #[cfg(windows)]
                {
                    let jwk = coordinates(&windows::public(name)?)?;
                    Ok(Self {
                        signer: Signer::WindowsTpm(name.clone()),
                        jwk,
                    })
                }
                #[cfg(not(windows))]
                {
                    let _ = name;
                    Err(trouble("open a Windows"))
                }
            }
            KeyLocation::WindowsProtected { protected } => {
                #[cfg(windows)]
                return Self::from_pkcs8(&windows::unprotect(protected)?);
                #[cfg(not(windows))]
                {
                    let _ = protected;
                    Err(trouble("open a Windows"))
                }
            }
        }
    }

    pub(crate) fn fingerprint(&self) -> String {
        // Without serde_json's preserve_order feature, the JWK's keys are sorted.
        sha256(self.jwk.to_string().as_bytes())
    }

    pub(crate) fn jwk(&self) -> &Value {
        &self.jwk
    }

    fn sign(&self, typ: &str, public: bool, body: &Value) -> Result<String, KeyError> {
        let mut header = json!({"alg": "ES256", "typ": typ});
        if public {
            header["jwk"] = self.jwk.clone();
        }
        let statement = format!(
            "{}.{}",
            URL_SAFE_NO_PAD.encode(header.to_string()),
            URL_SAFE_NO_PAD.encode(body.to_string())
        );
        let signature = match &self.signer {
            Signer::Software(pair) => pair
                .sign(&SystemRandom::new(), statement.as_bytes())
                .map_err(|_| trouble("sign with"))?
                .as_ref()
                .to_vec(),
            #[cfg(target_os = "linux")]
            Signer::LinuxTpm { public, private } => {
                tpm::sign(public, private, statement.as_bytes())?
            }
            #[cfg(windows)]
            Signer::WindowsTpm(name) => windows::sign(name, statement.as_bytes())?,
        };
        Ok(format!("{statement}.{}", URL_SAFE_NO_PAD.encode(signature)))
    }

    pub(crate) fn proof(
        &self,
        method: &str,
        url: &str,
        access: Option<&str>,
        body: Option<&[u8]>,
    ) -> Result<String, KeyError> {
        let mut claims = json!({
            "htm": method,
            "htu": url.split_once('?').map_or(url, |(head, _)| head),
            "iat": now()?,
            "jti": random_id()?,
            "host": host_id(),
        });
        if let Some(access) = access {
            claims["ath"] = sha256(access.as_bytes()).into();
        }
        if let Some(body) = body {
            claims["bht"] = sha256(body).into();
        }
        self.sign("dpop+jwt", true, &claims)
    }

    pub(crate) fn assertion(&self, worker_id: &str, audience: &str) -> Result<String, KeyError> {
        let now = now()?;
        self.sign(
            "JWT",
            false,
            &json!({
                "iss": worker_id, "sub": worker_id, "aud": audience,
                "iat": now, "exp": now + 60, "jti": random_id()?,
            }),
        )
    }
}

pub(crate) fn now() -> Result<u64, KeyError> {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|time| time.as_secs())
        .map_err(|_| {
            KeyError("The worker's clock needs to be set before authenticating.".to_owned())
        })
}

/// The name the operator can compare with the registered machine.
#[must_use]
pub fn hostname() -> String {
    std::env::var("COMPUTERNAME")
        .ok()
        .or_else(|| std::env::var("HOSTNAME").ok())
        .or_else(|| std::fs::read_to_string("/etc/hostname").ok())
        .filter(|name| !name.trim().is_empty())
        .map_or_else(
            || {
                std::process::Command::new("hostname")
                    .output()
                    .ok()
                    .filter(|output| output.status.success())
                    .and_then(|output| String::from_utf8(output.stdout).ok())
                    .map_or_else(|| "worker".to_owned(), |name| name.trim().to_owned())
            },
            |name| name.trim().to_owned(),
        )
}

fn host_id() -> &'static str {
    static HOST: std::sync::OnceLock<String> = std::sync::OnceLock::new();
    HOST.get_or_init(|| {
        let machine = std::fs::read_to_string("/etc/machine-id").unwrap_or_default();
        sha256(format!("{}:{}:{}", SERVICE, hostname(), machine.trim()).as_bytes())
    })
}

#[cfg(target_os = "linux")]
mod tpm;
#[cfg(windows)]
mod windows;

#[cfg(test)]
mod tests {
    use super::*;
    use ring::signature::{ECDSA_P256_SHA256_FIXED, UnparsedPublicKey};

    #[cfg(target_os = "macos")]
    #[test]
    #[ignore = "requires an unlocked worker Keychain"]
    fn keychain_reopens_the_registered_key() -> Result<(), KeyError> {
        let (location, original) = Key::generate(true)?;
        assert!(matches!(location, KeyLocation::Keychain { .. }));
        let reopened = Key::open(&location);
        location.delete();
        assert_eq!(original.fingerprint(), reopened?.fingerprint());
        Ok(())
    }

    #[test]
    fn software_fallback_reopens_the_same_key_and_proves_possession() -> Result<(), KeyError> {
        let (location, first) = Key::generate(false)?;
        let reopened = Key::open(&location)?;
        assert_eq!(first.fingerprint(), reopened.fingerprint());
        let mut point = vec![4];
        for name in ["x", "y"] {
            let coordinate = first.jwk()[name].as_str().ok_or_else(|| trouble("read"))?;
            point.extend(
                URL_SAFE_NO_PAD
                    .decode(coordinate)
                    .map_err(|_| trouble("decode"))?,
            );
        }
        let proof = reopened.proof("GET", "https://iki.example/me?key=1", Some("access"), None)?;
        let (claims, signature) = proof.rsplit_once('.').ok_or_else(|| trouble("split"))?;
        let signature = URL_SAFE_NO_PAD
            .decode(signature)
            .map_err(|_| trouble("decode"))?;
        UnparsedPublicKey::new(&ECDSA_P256_SHA256_FIXED, point)
            .verify(claims.as_bytes(), &signature)
            .map_err(|_| trouble("verify"))?;
        Ok(())
    }
}
