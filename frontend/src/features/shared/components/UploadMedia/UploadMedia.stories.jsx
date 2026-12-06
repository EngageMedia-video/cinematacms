import { useState } from 'react';
import { expect, userEvent, within } from 'storybook/test';
import {
	AllowDownloadCheckbox,
	CategoryCheckboxGroup,
	EnableCommentsCheckbox,
	MediaCountrySelect,
	MediaLanguageSelect,
	RestrictedPasswordField,
	StatusRadioGroup,
	SynopsisField,
	TagsField,
	TitleField,
	YearProducedField,
} from '.';

const LANGUAGES = [
	{ code: 'fil', title: 'Filipino' },
	{ code: 'id', title: 'Indonesian' },
	{ code: 'en', title: 'English' },
];
const COUNTRIES = [
	{ code: 'PH', title: 'Philippines' },
	{ code: 'ID', title: 'Indonesia' },
	{ code: 'MM', title: 'Myanmar' },
];
const CATEGORIES = [
	{ id: 1, title: 'Documentary' },
	{ id: 2, title: 'Short Film' },
	{ id: 3, title: 'Animation' },
];

const FILLED = {
	title: 'River Keepers',
	description: 'Fishers on the Pasig river organise to keep their waters clean.',
	year: '2025',
	language: 'fil',
	country: 'PH',
	categories: [1],
	tags: 'environment, river',
	status: 'restricted',
	password: '',
	enableComments: true,
	allowDownload: false,
};

function MetadataForm({ initial }) {
	const [media, setMedia] = useState(initial);
	const set = (field) => (value) => setMedia((current) => ({ ...current, [field]: value }));

	return (
		<form className="flex w-[560px] flex-col gap-5" onSubmit={(event) => event.preventDefault()}>
			<TitleField id="title" value={media.title} onChange={set('title')} />
			<SynopsisField id="description" value={media.description} onChange={set('description')} />
			<YearProducedField id="year" value={media.year} onChange={set('year')} />
			<MediaLanguageSelect id="language" value={media.language} onChange={set('language')} options={LANGUAGES} />
			<MediaCountrySelect id="country" value={media.country} onChange={set('country')} options={COUNTRIES} />
			<CategoryCheckboxGroup
				id="categories"
				value={media.categories}
				onChange={set('categories')}
				options={CATEGORIES}
			/>
			<TagsField id="tags" value={media.tags} onChange={set('tags')} />
			<StatusRadioGroup name="status" value={media.status} onChange={set('status')} />
			{media.status === 'restricted' ? (
				<RestrictedPasswordField password={media.password} onPasswordChange={set('password')} />
			) : null}
			<EnableCommentsCheckbox checked={media.enableComments} onChange={set('enableComments')} />
			<AllowDownloadCheckbox checked={media.allowDownload} onChange={set('allowDownload')} />
		</form>
	);
}

const meta = {
	title: 'Components/Inputs/Upload Media Fields',
	tags: ['autodocs'],
	parameters: {
		docs: {
			description: {
				component:
					'The controlled metadata fields that single upload and bulk upload share. Each field takes `value` and `onChange`, and the form that composes them owns the state, so one field set serves both flows. Language, country and category options come from the taxonomy endpoints through `useTaxonomies`; these stories pass sample options instead.',
			},
		},
	},
};

export default meta;

export const Empty = {
	render: () => (
		<MetadataForm
			initial={{
				...FILLED,
				title: '',
				description: '',
				year: '',
				language: '',
				country: '',
				categories: [],
				tags: '',
				status: 'public',
			}}
		/>
	),
};

export const Filled = {
	render: () => <MetadataForm initial={FILLED} />,
	play: async ({ canvasElement }) => {
		const canvas = within(canvasElement);
		await expect(canvas.getByLabelText('Enter Password')).toBeVisible();
		await userEvent.click(canvas.getByRole('radio', { name: 'Public' }));
		await expect(canvas.queryByLabelText('Enter Password')).toBeNull();
	},
};
