import { useMutation } from '@tanstack/react-query';
import { getCSRFToken } from '../../add-media/utils/helpers';

// The contact view answers a background send with JSON instead of re-rendering the page.
export function useSendMessage(action) {
	return useMutation({
		mutationFn: async (body) => {
			const response = await fetch(action, {
				method: 'POST',
				body,
				credentials: 'same-origin',
				headers: { 'X-CSRFToken': getCSRFToken(), 'X-Requested-With': 'XMLHttpRequest' },
			});
			const data = await response.json().catch(() => null);
			if (response.ok && data?.success) {
				window.CinemataAnalytics?.trackEvents(data.analytics_events);
				return data;
			}
			const error = new Error(`The message was not sent: ${response.status}`);
			error.fieldErrors = data?.errors || null;
			throw error;
		},
	});
}
