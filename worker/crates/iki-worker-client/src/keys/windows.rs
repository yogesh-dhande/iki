//! Narrow wrappers around CNG's Platform Crypto Provider and user-scoped DPAPI.
#![allow(unsafe_code)]

use std::ptr::{null, null_mut};

use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use ring::digest;
use windows_sys::Win32::{
    Foundation::LocalFree,
    Security::Cryptography::{
        BCRYPT_ECCPUBLIC_BLOB, BCRYPT_ECDSA_PUBLIC_P256_MAGIC, CRYPT_INTEGER_BLOB,
        CRYPTPROTECT_UI_FORBIDDEN, CryptProtectData, CryptUnprotectData,
        MS_PLATFORM_CRYPTO_PROVIDER, NCRYPT_ECDSA_P256_ALGORITHM, NCRYPT_EXPORT_POLICY_PROPERTY,
        NCRYPT_HANDLE, NCRYPT_SILENT_FLAG, NCryptCreatePersistedKey, NCryptDeleteKey,
        NCryptExportKey, NCryptFinalizeKey, NCryptFreeObject, NCryptOpenKey,
        NCryptOpenStorageProvider, NCryptSetProperty, NCryptSignHash,
    },
};

use super::{KeyError, trouble};

struct Handle(NCRYPT_HANDLE);

impl Drop for Handle {
    fn drop(&mut self) {
        if self.0 != 0 {
            // SAFETY: the handle is owned here and released once.
            unsafe { NCryptFreeObject(self.0) };
        }
    }
}

fn status(code: i32, operation: &str) -> Result<(), KeyError> {
    if code == 0 {
        Ok(())
    } else {
        Err(KeyError(format!(
            "Windows CNG could not {operation} (0x{code:08x})."
        )))
    }
}

fn provider() -> Result<Handle, KeyError> {
    let mut handle = Handle(0);
    // SAFETY: the output pointer is writable and the provider name is static UTF-16.
    let result =
        unsafe { NCryptOpenStorageProvider(&mut handle.0, MS_PLATFORM_CRYPTO_PROVIDER, 0) };
    status(result, "open the TPM provider")?;
    Ok(handle)
}

fn open(name: &str) -> Result<Handle, KeyError> {
    let provider = provider()?;
    let name: Vec<_> = name.encode_utf16().chain([0]).collect();
    let mut key = Handle(0);
    // SAFETY: provider remains open, name is terminated and key is a writable output.
    let result =
        unsafe { NCryptOpenKey(provider.0, &mut key.0, name.as_ptr(), 0, NCRYPT_SILENT_FLAG) };
    status(result, "open the worker key")?;
    Ok(key)
}

fn point(key: &Handle) -> Result<Vec<u8>, KeyError> {
    let mut blob = [0u8; 72];
    let mut written = 0;
    // SAFETY: the stated output length equals the allocated buffer, with valid output size pointer.
    let result = unsafe {
        NCryptExportKey(
            key.0,
            0,
            BCRYPT_ECCPUBLIC_BLOB,
            null(),
            blob.as_mut_ptr(),
            72,
            &mut written,
            0,
        )
    };
    status(result, "export the public key")?;
    if written != 72
        || blob[..4] != BCRYPT_ECDSA_PUBLIC_P256_MAGIC.to_le_bytes()
        || blob[4..8] != 32u32.to_le_bytes()
    {
        return Err(trouble("read a P-256 public"));
    }
    Ok([&[4], &blob[8..]].concat())
}

pub(super) fn create(name: &str) -> Result<Vec<u8>, KeyError> {
    let provider = provider()?;
    let name: Vec<_> = name.encode_utf16().chain([0]).collect();
    let mut key = Handle(0);
    // SAFETY: CNG owns the handle it writes; all names are terminated and provider remains open.
    let result = unsafe {
        NCryptCreatePersistedKey(
            provider.0,
            &mut key.0,
            NCRYPT_ECDSA_P256_ALGORITHM,
            name.as_ptr(),
            0,
            NCRYPT_SILENT_FLAG,
        )
    };
    status(result, "create a TPM key")?;
    let policy = 0u32.to_le_bytes();
    // SAFETY: policy is a four-byte DWORD and the key hasn't been finalized.
    let result =
        unsafe { NCryptSetProperty(key.0, NCRYPT_EXPORT_POLICY_PROPERTY, policy.as_ptr(), 4, 0) };
    status(result, "make the key non-exportable")?;
    // SAFETY: the handle owns an initialized, non-finalized CNG key.
    status(
        unsafe { NCryptFinalizeKey(key.0, NCRYPT_SILENT_FLAG) },
        "finalize the TPM key",
    )?;
    point(&key)
}

pub(super) fn public(name: &str) -> Result<Vec<u8>, KeyError> {
    point(&open(name)?)
}

pub(super) fn sign(name: &str, statement: &[u8]) -> Result<Vec<u8>, KeyError> {
    let key = open(name)?;
    let digest = digest::digest(&digest::SHA256, statement);
    let mut signature = vec![0; 64];
    let mut written = 0;
    // SAFETY: the hash and signature buffers have the declared lengths. ECDSA has no padding.
    let result = unsafe {
        NCryptSignHash(
            key.0,
            null(),
            digest.as_ref().as_ptr(),
            32,
            signature.as_mut_ptr(),
            64,
            &mut written,
            NCRYPT_SILENT_FLAG,
        )
    };
    status(result, "sign with the TPM key")?;
    if written != 64 {
        return Err(trouble("read a P-256 signature from"));
    }
    Ok(signature)
}

pub(super) fn delete(name: &str) -> Result<(), KeyError> {
    let mut key = open(name)?;
    // SAFETY: NCryptDeleteKey consumes the handle only on success.
    let result = unsafe { NCryptDeleteKey(key.0, NCRYPT_SILENT_FLAG) };
    status(result, "delete the TPM key")?;
    key.0 = 0;
    Ok(())
}

struct DpapiBlob(CRYPT_INTEGER_BLOB);

impl Drop for DpapiBlob {
    fn drop(&mut self) {
        if !self.0.pbData.is_null() {
            // SAFETY: DPAPI allocated this array and ownership has not been transferred.
            unsafe {
                std::slice::from_raw_parts_mut(self.0.pbData, self.0.cbData as usize).fill(0);
                LocalFree(self.0.pbData.cast());
            }
        }
    }
}

fn dpapi(input: &[u8], protecting: bool) -> Result<Vec<u8>, KeyError> {
    let input = CRYPT_INTEGER_BLOB {
        cbData: u32::try_from(input.len()).map_err(|_| trouble("read"))?,
        pbData: input.as_ptr().cast_mut(),
    };
    let mut output = DpapiBlob(CRYPT_INTEGER_BLOB {
        cbData: 0,
        pbData: null_mut(),
    });
    // SAFETY: DPAPI reads the input blob and, on success, allocates the output owned by our guard.
    // The machine-scope flag is omitted, so only this Windows account can unwrap the key.
    let ok = unsafe {
        if protecting {
            CryptProtectData(
                &input,
                null(),
                null(),
                null(),
                null(),
                CRYPTPROTECT_UI_FORBIDDEN,
                &mut output.0,
            )
        } else {
            CryptUnprotectData(
                &input,
                null_mut(),
                null(),
                null(),
                null(),
                CRYPTPROTECT_UI_FORBIDDEN,
                &mut output.0,
            )
        }
    };
    if ok == 0 || output.0.pbData.is_null() {
        return Err(trouble("access through DPAPI"));
    }
    // SAFETY: successful DPAPI returned a valid array of the stated length, held by output.
    Ok(unsafe { std::slice::from_raw_parts(output.0.pbData, output.0.cbData as usize) }.to_vec())
}

pub(super) fn protect(pkcs8: &[u8]) -> Result<String, KeyError> {
    Ok(URL_SAFE_NO_PAD.encode(dpapi(pkcs8, true)?))
}

pub(super) fn unprotect(protected: &str) -> Result<Vec<u8>, KeyError> {
    let input = URL_SAFE_NO_PAD
        .decode(protected)
        .map_err(|_| trouble("decode"))?;
    dpapi(&input, false)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dpapi_round_trips_for_this_account() {
        let plain = b"development test data";
        let wrapped = protect(plain).unwrap();
        assert_ne!(wrapped, URL_SAFE_NO_PAD.encode(plain));
        assert_eq!(unprotect(&wrapped).unwrap(), plain);
    }
}
