# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Strict wrappers around Plane's instance encryption.

plane.license.utils.encryption returns "" on failure; for tokens that silently
turns a bad SECRET_KEY into a logged-out integration, so these raise instead.
"""

from plane.license.utils.encryption import decrypt_data, encrypt_data


class SecretError(RuntimeError):
    pass


def encrypt_secret(value: str) -> str:
    if not value:
        return ""
    encrypted = encrypt_data(value)
    if not encrypted:
        raise SecretError("Could not encrypt secret")
    return encrypted


def decrypt_secret(value: str) -> str:
    if not value:
        return ""
    decrypted = decrypt_data(value)
    if not decrypted:
        raise SecretError("Could not decrypt secret (was SECRET_KEY changed?)")
    return decrypted
