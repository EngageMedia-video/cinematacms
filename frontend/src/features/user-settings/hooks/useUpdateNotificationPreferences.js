import { useMutation, useQueryClient } from '@tanstack/react-query';
import getCSRFToken from '../../../static/js/functions/getCSRFToken';

// DRF nests field errors, as in {"channels_by_type": {"like": ["..."]}}, so collect every message.
function errorMessages(body) {
	if (typeof body === 'string') return [body];
	if (Array.isArray(body)) return body.flatMap(errorMessages);
	if (body && typeof body === 'object') return Object.values(body).flatMap(errorMessages);
	return [];
}

export function useUpdateNotificationPreferences() {
	const queryClient = useQueryClient();
	return useMutation({
		mutationFn: async (patch) => {
			const r = await fetch('/api/v2/notifications/preferences/', {
				method: 'PATCH',
				headers: {
					'Content-Type': 'application/json',
					'X-CSRFToken': getCSRFToken(),
				},
				body: JSON.stringify(patch),
			});
			if (!r.ok) {
				// Parse JSON error body when possible; otherwise fall back to a
				// generic message so Django DEBUG=True HTML stack traces aren't
				// rendered into the form.
				let detail = 'Server error';
				try {
					const body = await r.json();
					// `||` not `??`: empty strings must fall through to the
					// default so we never render `Failed to update (400): `.
					detail = body.detail || errorMessages(body).join(', ') || detail;
				} catch {
					// Non-JSON response — leave the generic message in place.
				}
				throw new Error(`Failed to update preferences (${r.status}): ${detail}`);
			}
			return r.json();
		},
		onSuccess: async (data) => {
			window.CinemataAnalytics?.track('notification_preferences_save');
			// A fetch still in flight may carry the choices from before this save, so stop it before
			// storing the answer. Later refetches still run and show newer choices.
			await queryClient.cancelQueries({ queryKey: ['notification-preferences'] });
			queryClient.setQueryData(['notification-preferences'], data);
		},
	});
}
