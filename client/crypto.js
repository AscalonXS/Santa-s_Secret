(function (root) {
  'use strict';

  const PBKDF2_ITERATIONS = 210000;
  const PRIVATE_KEY_SALT_BYTES = 16;
  const AES_GCM_IV_BYTES = 12;
  const AES_GCM_TAG_BITS = 128;
  const MAX_MESSAGE_LENGTH = 1000;
  const HKDF_SALT = new TextEncoder().encode('secret-santa-v1');
  const encoder = new TextEncoder();
  const decoder = new TextDecoder('utf-8', { fatal: true });

  class SantaCryptoError extends Error {
    constructor(code, message, cause) {
      super(message);
      this.name = 'SantaCryptoError';
      this.code = code;
      if (cause !== undefined) this.cause = cause;
    }
  }

  function getSubtleCrypto() {
    if (!root.crypto || !root.crypto.subtle || typeof root.crypto.getRandomValues !== 'function') {
      throw new SantaCryptoError(
        'CRYPTO_UNAVAILABLE',
        'Web Crypto is unavailable. Use a secure context such as http://localhost.'
      );
    }
    return root.crypto.subtle;
  }

  function toBase64(bytes) {
    let binary = '';
    const chunkSize = 0x8000;
    for (let offset = 0; offset < bytes.length; offset += chunkSize) {
      const chunk = bytes.subarray(offset, Math.min(offset + chunkSize, bytes.length));
      binary += String.fromCharCode.apply(null, chunk);
    }
    return root.btoa(binary);
  }

  function fromBase64(value, expectedLength) {
    if (typeof value !== 'string' || value.length === 0 || value.length % 4 !== 0 ||
        !/^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/.test(value)) {
      throw new TypeError('Invalid standard Base64 value.');
    }

    const binary = root.atob(value);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i += 1) {
      bytes[i] = binary.charCodeAt(i);
    }
    if (expectedLength !== undefined && bytes.length !== expectedLength) {
      throw new TypeError('Decoded Base64 value has an unexpected length.');
    }
    return bytes;
  }

  function requireString(value, fieldName) {
    if (typeof value !== 'string' || value.length === 0) {
      throw new TypeError(fieldName + ' must be a non-empty string.');
    }
  }

  function requireRole(senderRole) {
    if (senderRole !== 'SANTA' && senderRole !== 'RECIPIENT') {
      throw new TypeError('senderRole must be SANTA or RECIPIENT.');
    }
  }

  function validatePlaintext(plaintext) {
    if (typeof plaintext !== 'string') {
      throw new TypeError('plaintext must be a string.');
    }
    const length = Array.from(plaintext).length;
    if (length < 1 || length > MAX_MESSAGE_LENGTH) {
      throw new TypeError('plaintext must contain between 1 and 1000 characters.');
    }
  }

  async function importPassphraseKey(passphrase, salt, iterations, usages) {
    if (typeof passphrase !== 'string' || passphrase.length === 0) {
      throw new TypeError('passphrase must be a non-empty string.');
    }
    const subtle = getSubtleCrypto();
    const material = await subtle.importKey(
      'raw', encoder.encode(passphrase), 'PBKDF2', false, ['deriveKey']
    );
    return subtle.deriveKey(
      { name: 'PBKDF2', hash: 'SHA-256', salt: salt, iterations: iterations },
      material,
      { name: 'AES-GCM', length: 256 },
      false,
      usages
    );
  }

  const SantaCrypto = {
    async generateIdentity() {
      const subtle = getSubtleCrypto();
      // The private key must be extractable here so it can be wrapped for backup.
      const pair = await subtle.generateKey(
        { name: 'ECDH', namedCurve: 'P-256' },
        true,
        ['deriveBits']
      );
      const publicBytes = new Uint8Array(await subtle.exportKey('raw', pair.publicKey));
      return {
        publicKeyB64: toBase64(publicBytes),
        privateKey: pair.privateKey
      };
    },

    async wrapPrivateKey(privateKey, passphrase) {
      if (!privateKey || privateKey.type !== 'private' || privateKey.algorithm.name !== 'ECDH') {
        throw new TypeError('privateKey must be an ECDH private CryptoKey.');
      }
      if (typeof passphrase !== 'string' || passphrase.length === 0) {
        throw new TypeError('passphrase must be a non-empty string.');
      }

      const subtle = getSubtleCrypto();
      const salt = root.crypto.getRandomValues(new Uint8Array(PRIVATE_KEY_SALT_BYTES));
      const iv = root.crypto.getRandomValues(new Uint8Array(AES_GCM_IV_BYTES));
      const wrappingKey = await importPassphraseKey(
        passphrase, salt, PBKDF2_ITERATIONS, ['encrypt']
      );
      const pkcs8 = new Uint8Array(await subtle.exportKey('pkcs8', privateKey));

      try {
        const encrypted = await subtle.encrypt(
          { name: 'AES-GCM', iv: iv, tagLength: AES_GCM_TAG_BITS },
          wrappingKey,
          pkcs8
        );
        return {
          salt: toBase64(salt),
          iters: PBKDF2_ITERATIONS,
          iv: toBase64(iv),
          ciphertext: toBase64(new Uint8Array(encrypted))
        };
      } finally {
        pkcs8.fill(0);
      }
    },

    async unwrapPrivateKey(wrapped, passphrase) {
      try {
        if (!wrapped || typeof wrapped !== 'object' ||
            !Number.isSafeInteger(wrapped.iters) || wrapped.iters < PBKDF2_ITERATIONS) {
          throw new TypeError('Invalid wrapped private key.');
        }
        const salt = fromBase64(wrapped.salt, PRIVATE_KEY_SALT_BYTES);
        const iv = fromBase64(wrapped.iv, AES_GCM_IV_BYTES);
        const ciphertext = fromBase64(wrapped.ciphertext);
        if (ciphertext.length < 16) throw new TypeError('Invalid wrapped ciphertext.');

        const subtle = getSubtleCrypto();
        const wrappingKey = await importPassphraseKey(
          passphrase, salt, wrapped.iters, ['decrypt']
        );
        const pkcs8 = await subtle.decrypt(
          { name: 'AES-GCM', iv: iv, tagLength: AES_GCM_TAG_BITS },
          wrappingKey,
          ciphertext
        );
        // Restored private keys are deliberately non-extractable.
        return await subtle.importKey(
          'pkcs8', pkcs8,
          { name: 'ECDH', namedCurve: 'P-256' },
          false,
          ['deriveBits']
        );
      } catch (error) {
        if (error instanceof SantaCryptoError && error.code === 'CRYPTO_UNAVAILABLE') throw error;
        throw new SantaCryptoError(
          'BAD_PASSPHRASE',
          'The passphrase is incorrect or the private-key backup is invalid.',
          error
        );
      }
    },

    async deriveChannelKey(privateKey, peerPublicKeyB64, channelKey) {
      requireString(channelKey, 'channelKey');
      if (!privateKey || privateKey.type !== 'private' || privateKey.algorithm.name !== 'ECDH') {
        throw new TypeError('privateKey must be an ECDH private CryptoKey.');
      }

      const subtle = getSubtleCrypto();
      const peerBytes = fromBase64(peerPublicKeyB64, 65);
      if (peerBytes[0] !== 0x04) throw new TypeError('Public key must be an uncompressed P-256 point.');
      const peerPublicKey = await subtle.importKey(
        'raw', peerBytes,
        { name: 'ECDH', namedCurve: 'P-256' },
        false,
        []
      );
      const sharedSecret = await subtle.deriveBits(
        { name: 'ECDH', public: peerPublicKey },
        privateKey,
        256
      );
      const hkdfMaterial = await subtle.importKey('raw', sharedSecret, 'HKDF', false, ['deriveKey']);
      return subtle.deriveKey(
        {
          name: 'HKDF',
          hash: 'SHA-256',
          salt: HKDF_SALT,
          info: encoder.encode(channelKey)
        },
        hkdfMaterial,
        { name: 'AES-GCM', length: 256 },
        false,
        ['encrypt', 'decrypt']
      );
    },

    async encrypt(channelCryptoKey, plaintext, channelKey, senderRole) {
      requireString(channelKey, 'channelKey');
      requireRole(senderRole);
      validatePlaintext(plaintext);
      if (!channelCryptoKey || channelCryptoKey.algorithm.name !== 'AES-GCM') {
        throw new TypeError('channelCryptoKey must be an AES-GCM CryptoKey.');
      }

      const subtle = getSubtleCrypto();
      const iv = root.crypto.getRandomValues(new Uint8Array(AES_GCM_IV_BYTES));
      const additionalData = encoder.encode(channelKey + '|' + senderRole);
      const encrypted = await subtle.encrypt(
        {
          name: 'AES-GCM',
          iv: iv,
          additionalData: additionalData,
          tagLength: AES_GCM_TAG_BITS
        },
        channelCryptoKey,
        encoder.encode(plaintext)
      );
      return {
        iv: toBase64(iv),
        ciphertext: toBase64(new Uint8Array(encrypted))
      };
    },

    async decrypt(channelCryptoKey, ivB64, ciphertextB64, channelKey, senderRole) {
      try {
        requireString(channelKey, 'channelKey');
        requireRole(senderRole);
        if (!channelCryptoKey || channelCryptoKey.algorithm.name !== 'AES-GCM') {
          throw new TypeError('channelCryptoKey must be an AES-GCM CryptoKey.');
        }
        const iv = fromBase64(ivB64, AES_GCM_IV_BYTES);
        const ciphertext = fromBase64(ciphertextB64);
        if (ciphertext.length < 16) throw new TypeError('Ciphertext is too short.');
        const additionalData = encoder.encode(channelKey + '|' + senderRole);
        const plaintext = await getSubtleCrypto().decrypt(
          {
            name: 'AES-GCM',
            iv: iv,
            additionalData: additionalData,
            tagLength: AES_GCM_TAG_BITS
          },
          channelCryptoKey,
          ciphertext
        );
        return decoder.decode(plaintext);
      } catch (error) {
        if (error instanceof SantaCryptoError && error.code === 'CRYPTO_UNAVAILABLE') throw error;
        throw new SantaCryptoError(
          'DECRYPT_FAILED',
          'Could not decrypt this private message.',
          error
        );
      }
    },

    async fingerprint(publicKeyB64) {
      const publicKeyBytes = fromBase64(publicKeyB64, 65);
      const digest = new Uint8Array(await getSubtleCrypto().digest('SHA-256', publicKeyBytes));
      const firstEightBytes = Array.from(digest.subarray(0, 8));
      const hex = firstEightBytes.map(function (byte) {
        return byte.toString(16).padStart(2, '0');
      }).join('').toUpperCase();
      return hex.match(/.{4}/g).join(' ');
    }
  };

  // Normalize every public API failure to SantaCryptoError, as required by the contract.
  Object.keys(SantaCrypto).forEach(function (methodName) {
    const implementation = SantaCrypto[methodName];
    SantaCrypto[methodName] = async function () {
      try {
        return await implementation.apply(this, arguments);
      } catch (error) {
        if (error instanceof SantaCryptoError) throw error;
        const code = methodName === 'unwrapPrivateKey' ? 'BAD_PASSPHRASE' :
          methodName === 'decrypt' ? 'DECRYPT_FAILED' : 'CRYPTO_ERROR';
        throw new SantaCryptoError(
          code,
          error && error.message ? error.message : 'Cryptographic operation failed.',
          error
        );
      }
    };
  });

  root.SantaCryptoError = SantaCryptoError;
  root.SantaCrypto = SantaCrypto;

  // Allows the same file to be tested with Node.js without changing browser usage.
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { SantaCrypto: SantaCrypto, SantaCryptoError: SantaCryptoError };
  }
})(typeof globalThis !== 'undefined' ? globalThis : this);
