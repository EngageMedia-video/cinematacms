import { expect, within } from 'storybook/test';
import { LinkifiedText } from './LinkifiedText';

const meta = {
	title: 'Components/Typography/Linkified Text',
	component: LinkifiedText,
	tags: ['autodocs'],
	parameters: {
		docs: {
			description: {
				component:
					'Renders user-written plain text and turns each bare URL into a `nofollow` link. Author markup stays text, so a comment or description can never inject HTML. Callers format the text between links through `renderText`.',
			},
		},
	},
	argTypes: {
		text: {
			control: 'text',
			description: 'Plain text that may contain bare URLs or `www.` hosts.',
			table: { type: { summary: 'string' } },
		},
		allowTrailingLink: {
			control: 'boolean',
			description: 'Whether a URL at the very end of the text becomes a link.',
			table: { type: { summary: 'boolean' }, defaultValue: { summary: 'true' } },
		},
		renderText: {
			control: false,
			description: 'Formats each run of text between links, for example to highlight timestamps.',
			table: { type: { summary: '(text: string) => ReactNode' } },
		},
	},
	args: {
		text: 'Watch the full programme at https://cinemata.org/screenings and read more on www.engagemedia.org.',
	},
	render: (args) => (
		<p className="body-body-16-regular m-0 max-w-[480px] text-text-strong">
			<LinkifiedText {...args} />
		</p>
	),
};

export default meta;

export const Default = {
	play: async ({ canvasElement }) => {
		const canvas = within(canvasElement);
		await expect(canvas.getByRole('link', { name: 'https://cinemata.org/screenings' })).toHaveAttribute(
			'rel',
			'nofollow noopener'
		);
		await expect(canvas.getByRole('link', { name: 'www.engagemedia.org' })).toBeVisible();
	},
};

export const AuthorMarkupStaysText = {
	args: {
		text: 'Shared <b>bold</b> notes from https://cinemata.org/about',
	},
	play: async ({ canvasElement }) => {
		await expect(canvasElement.querySelector('b')).toBeNull();
		await expect(within(canvasElement).getByText(/<b>bold<\/b>/)).toBeVisible();
	},
};

export const CustomTextFormatting = {
	args: {
		text: 'Jump to 12:30 for the interview, transcript at https://cinemata.org/transcript',
		renderText: (text) =>
			text.split(/(\d{1,2}:\d{2})/).map((part, index) =>
				index % 2 === 1 ? (
					<strong key={index} className="text-text-accent">
						{part}
					</strong>
				) : (
					part
				)
			),
	},
};
