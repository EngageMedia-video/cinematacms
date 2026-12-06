import { expect, within } from 'storybook/test';
import { UserRoleBadge } from './UserRoleBadge';

const meta = {
	title: 'Components/Display/User Role Badge',
	component: UserRoleBadge,
	tags: ['autodocs'],
	parameters: {
		docs: {
			description: {
				component:
					'Shows a member\'s role next to their name, with a tooltip that explains it. The `manager` role reads "Moderator" to end users. Moderator wins when both flags are set, and a member with neither role gets no badge.',
			},
		},
	},
	argTypes: {
		isManager: {
			control: 'boolean',
			description: 'Shows the Moderator badge.',
			table: { type: { summary: 'boolean' } },
		},
		isTrusted: {
			control: 'boolean',
			description: 'Shows the Trusted badge when the member is not a moderator.',
			table: { type: { summary: 'boolean' } },
		},
	},
	render: (args) => (
		<div className="inline-flex bg-bg-page p-6">
			<UserRoleBadge {...args} />
		</div>
	),
};

export default meta;

export const Moderator = {
	args: { isManager: true },
	play: async ({ canvasElement }) => {
		await expect(within(canvasElement).getByLabelText('Role: Moderator')).toHaveTextContent('Moderator');
	},
};

export const Trusted = {
	args: { isTrusted: true },
	play: async ({ canvasElement }) => {
		await expect(within(canvasElement).getByLabelText('Role: Trusted')).toHaveTextContent('Trusted');
	},
};
