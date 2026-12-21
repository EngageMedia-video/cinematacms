import { QueryClient } from '@tanstack/react-query';

const contactQueryClient = new QueryClient({
	defaultOptions: {
		mutations: { retry: false },
	},
});

export default contactQueryClient;
