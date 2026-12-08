import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';

import { useUpdateNotificationPreferences } from './useUpdateNotificationPreferences';

const QUERY_KEY = ['notification-preferences'];
const BEFORE = {
	delivery_channels: [],
	categories: [{ key: 'activity', types: [{ key: 'like', channels: ['in_app'] }] }],
};
const SAVED = { delivery_channels: [], categories: [{ key: 'activity', types: [{ key: 'like', channels: [] }] }] };

afterEach(() => {
	vi.unstubAllGlobals();
});

it('keeps the saved answer when a fetch started before the save returns after it', async () => {
	const client = new QueryClient({ defaultOptions: { mutations: { retry: false }, queries: { retry: false } } });
	const wrapper = ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
	vi.stubGlobal(
		'fetch',
		vi.fn(async () => ({ ok: true, status: 200, json: async () => SAVED }))
	);

	// A refetch, say on window focus, that the server answers before the save but that arrives late.
	let answerLateFetch;
	client.setQueryData(QUERY_KEY, BEFORE);
	const lateFetch = client
		.fetchQuery({
			queryKey: QUERY_KEY,
			queryFn: () => new Promise((resolve) => (answerLateFetch = () => resolve(BEFORE))),
		})
		.catch(() => {});

	const { result } = renderHook(() => useUpdateNotificationPreferences(), { wrapper });
	act(() => result.current.mutate({ channels_by_type: { like: [] } }));
	await waitFor(() => expect(result.current.isSuccess).toBe(true));
	answerLateFetch();
	await lateFetch;

	expect(client.getQueryData(QUERY_KEY)).toEqual(SAVED);

	// A refetch after the save still shows a newer choice from the server.
	await client.fetchQuery({ queryKey: QUERY_KEY, queryFn: async () => BEFORE, staleTime: 0 });
	expect(client.getQueryData(QUERY_KEY)).toEqual(BEFORE);
	client.clear();
});
