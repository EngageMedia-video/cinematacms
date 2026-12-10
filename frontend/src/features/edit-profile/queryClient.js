import { QueryClient } from '@tanstack/react-query';

const editProfileQueryClient = new QueryClient({
	defaultOptions: {
		mutations: { retry: false },
	},
});

export default editProfileQueryClient;
