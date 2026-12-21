import { QueryClient } from '@tanstack/react-query';

// A refetch on focus would drop a row whose status just changed, so the list refreshes when the view changes.
export function createFilmImpactQueryClient() {
	return new QueryClient({
		defaultOptions: {
			queries: { refetchOnWindowFocus: false, retry: false },
			mutations: { retry: false },
		},
	});
}
