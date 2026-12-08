import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { NotificationPreferencesForm } from './NotificationPreferencesForm';

// The preferences API's answer for a user who turned mentions and subtitle notices off, likes by email on, and
// gets replies by email only.
const PAGE = {
	delivery_channels: [
		{ key: 'in_app', label: 'App' },
		{ key: 'email', label: 'Email' },
	],
	categories: [
		{
			key: 'comments',
			label: 'Comments',
			types: [
				{
					key: 'comment',
					label: 'New comment on your media',
					user_can_disable: true,
					channels: ['in_app', 'email'],
				},
				{ key: 'reply', label: 'Reply to your comment', user_can_disable: true, channels: ['email'] },
				{ key: 'mention', label: 'You were mentioned in a comment', user_can_disable: true, channels: [] },
			],
		},
		{
			key: 'activity',
			label: 'Activity',
			types: [
				{
					key: 'like',
					label: 'Someone liked your media',
					user_can_disable: true,
					channels: ['in_app', 'email'],
				},
				{
					key: 'added_to_playlist',
					label: 'Your media was added to a playlist',
					user_can_disable: true,
					channels: ['in_app'],
				},
			],
		},
		{
			key: 'following',
			label: 'Following',
			types: [
				{ key: 'follow', label: 'Someone followed you', user_can_disable: true, channels: ['in_app', 'email'] },
				{
					key: 'new_media',
					label: 'New upload from someone you follow',
					user_can_disable: true,
					channels: ['in_app'],
				},
			],
		},
		{
			key: 'staff',
			label: 'Staff',
			types: [
				{
					key: 'media_uploaded',
					label: 'New media uploaded',
					user_can_disable: false,
					channels: ['in_app', 'email'],
				},
				{
					key: 'media_reported',
					label: 'Media was reported',
					user_can_disable: false,
					channels: ['in_app', 'email'],
				},
				{
					key: 'user_registered',
					label: 'New user registered',
					user_can_disable: true,
					channels: ['in_app'],
				},
			],
		},
		{
			key: 'account',
			label: 'Account',
			types: [
				{
					key: 'role_upgraded',
					label: 'Your account role changed',
					user_can_disable: false,
					channels: ['in_app', 'email'],
				},
			],
		},
		{
			key: 'my_media',
			label: 'My media',
			types: [
				{
					key: 'upload_received',
					label: 'Your upload was received',
					user_can_disable: true,
					channels: ['in_app', 'email'],
				},
				{
					key: 'media_published',
					label: 'Your media was published',
					user_can_disable: true,
					channels: ['in_app', 'email'],
				},
				{
					key: 'visibility_changed',
					label: "Your media's visibility changed",
					user_can_disable: true,
					channels: ['in_app', 'email'],
				},
				{
					key: 'subtitle_generated',
					label: 'Automatic subtitles are ready',
					user_can_disable: true,
					channels: [],
				},
			],
		},
	],
};

function PreferencesProvider(Story) {
	const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
	client.setQueryData(['notification-preferences'], PAGE);
	return (
		<QueryClientProvider client={client}>
			<div className="w-[420px] max-w-full rounded-[8px] bg-bg-surface px-[16px] pb-[16px] pt-[22px]">
				<Story />
			</div>
		</QueryClientProvider>
	);
}

const meta = {
	title: 'Notification/Preferences',
	component: NotificationPreferencesForm,
	tags: ['autodocs'],
	decorators: [PreferencesProvider],
	parameters: {
		docs: {
			description: {
				component:
					'The notification settings panel. It draws every type the preferences API returns, grouped by category, with one checkbox per delivery channel. Each channel turns on and off on its own, and a type with every channel unticked is off.',
			},
		},
	},
};

export default meta;

export const Default = {};
