import { useEffect, useState } from 'react';
import { expect, userEvent, within } from 'storybook/test';
import { YearChooserField } from './YearChooserField';

const meta = {
	title: 'Components/Inputs/Year Chooser Field',
	component: YearChooserField,
	tags: ['autodocs'],
	parameters: {
		docs: {
			description: {
				component:
					'Year-only picker. People can type a year, or open a paged grid of twelve years and choose one. The grid never offers a year after `maxYear`.',
			},
		},
	},
	argTypes: {
		label: {
			control: 'text',
			description: 'Field label.',
			table: { type: { summary: 'string' }, defaultValue: { summary: "'Year Produced'" } },
		},
		value: {
			control: 'text',
			description: 'Controlled year as a string.',
			table: { type: { summary: 'string' } },
		},
		onChange: {
			action: 'year-changed',
			description: 'Called with the typed or chosen year as a string.',
			table: { type: { summary: '(year: string) => void' } },
		},
		maxYear: {
			control: 'number',
			description: 'Latest year the grid offers.',
			table: { type: { summary: 'number' }, defaultValue: { summary: 'the current year' } },
		},
		error: {
			control: 'text',
			description: 'Error text. Marks the field invalid.',
			table: { type: { summary: 'string' } },
		},
		required: {
			control: 'boolean',
			description: 'Marks the field required.',
			table: { type: { summary: 'boolean' }, defaultValue: { summary: 'false' } },
		},
		name: {
			control: 'text',
			description: 'Form name of the hidden inputs the server-rendered form posts.',
			table: { type: { summary: 'string' } },
		},
	},
	args: {
		maxYear: 2026,
	},
	render: function ControlledYear(args) {
		const [year, setYear] = useState(args.value ?? '');
		useEffect(() => {
			setYear(args.value ?? '');
		}, [args.value]);
		return (
			<div className="w-[360px] pb-[300px]">
				<YearChooserField
					{...args}
					value={year}
					onChange={(next) => {
						setYear(next);
						args.onChange?.(next);
					}}
				/>
			</div>
		);
	},
};

export default meta;

export const Default = {
	play: async ({ canvasElement }) => {
		const canvas = within(canvasElement);
		await userEvent.click(canvas.getByRole('button', { name: 'Choose' }));
		await userEvent.click(canvas.getByRole('button', { name: '2024' }));
		await expect(canvas.getByRole('textbox', { name: /Year Produced/ })).toHaveValue('2024');
	},
};

export const WithValue = {
	args: { value: '2019' },
};

export const WithError = {
	args: { required: true, error: 'Enter the year the film was produced.' },
};
