/**
 * Authentication Service
 *
 * EXAMCRAFT-126: Die Anmeldung läuft als OIDC-BFF über das Backend
 * (`/api/v1/auth/login`); der Browser hält nur ein httpOnly-Session-Cookie.
 * Hier bleiben Profil und Logout. Alle Aufrufe senden das Cookie über
 * `credentials: 'include'`.
 */

import { UpdateProfileRequest, UserResponse } from '../types/auth';
import { AppError, appErrorFromResponse } from '../errors';

const API_BASE_URL = process.env.REACT_APP_API_URL || 'http://localhost:8000';

/** Backend limit (`AVATAR_MAX_UPLOAD_BYTES`), compared in test_ex429_nginx_upload_limits.py. */
export const AVATAR_MAX_FILE_MB = 2;

class AuthService {
  /**
   * URL, die den Login-Flow startet (Weiterleitung des ganzen Fensters).
   * `reauth` erzwingt eine frische Anmeldung beim IdP (Step-up), `returnTo`
   * is the relative in-app path the callback redirects to afterwards.
   */
  getLoginUrl(
    options: { reauth?: boolean; switchAccount?: boolean; returnTo?: string } = {},
  ): string {
    const params = new URLSearchParams();
    if (options.reauth) params.set('reauth', 'true');
    // `switchAccount`: account chooser at the IdP (prompt=select_account).
    if (options.switchAccount) params.set('switch_account', 'true');
    // The backend re-validates `return_to` (relative in-app paths only).
    if (options.returnTo) params.set('return_to', options.returnTo);
    const query = params.toString();
    return `${API_BASE_URL}/api/v1/auth/login${query ? `?${query}` : ''}`;
  }

  /**
   * Beendet die lokale Server-Session (die SSO-Session bei Zitadel bleibt).
   */
  async logout(): Promise<void> {
    const response = await fetch(`${API_BASE_URL}/api/v1/auth/logout`, {
      method: 'POST',
      credentials: 'include',
    });

    if (!response.ok && response.status !== 401) {
      throw await appErrorFromResponse(response, 'auth_logout_failed');
    }
  }

  /**
   * Get current user profile
   */
  async getProfile(): Promise<UserResponse> {
    const response = await fetch(`${API_BASE_URL}/api/auth/me`, {
      method: 'GET',
      credentials: 'include',
    });

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'auth_profile_load_failed');
    }

    return response.json();
  }

  /**
   * Update user profile
   */
  async updateProfile(data: UpdateProfileRequest): Promise<UserResponse> {
    const response = await fetch(`${API_BASE_URL}/api/auth/me`, {
      method: 'PATCH',
      credentials: 'include',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(data),
    });

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'auth_profile_update_failed');
    }

    return response.json();
  }

  /**
   * Upload a profile picture (replaces the IdP picture)
   */
  async uploadAvatar(file: File): Promise<UserResponse> {
    // Checked before the upload, see DocumentService.uploadDocument.
    if (file.size > AVATAR_MAX_FILE_MB * 1024 * 1024) {
      throw new AppError('auth_avatar_too_large', undefined, undefined, {
        max_mb: AVATAR_MAX_FILE_MB,
      });
    }

    const body = new FormData();
    body.append('file', file);
    const response = await fetch(`${API_BASE_URL}/api/auth/me/avatar`, {
      method: 'POST',
      credentials: 'include',
      body,
    });

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'auth_avatar_upload_failed');
    }

    return response.json();
  }

  /**
   * Remove the profile picture (uploaded or from the IdP)
   */
  async deleteAvatar(): Promise<UserResponse> {
    const response = await fetch(`${API_BASE_URL}/api/auth/me/avatar`, {
      method: 'DELETE',
      credentials: 'include',
    });

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'auth_avatar_delete_failed');
    }

    return response.json();
  }
}

const authService = new AuthService();
export default authService;
