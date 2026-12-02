"""Targeted contract checks; no HTTP server, bridge or persistence required."""

import inspect
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent / 'py'))
from battery import analyze, normalize_table
from instruments.dataset import to_table
from instruments.readers import neware_text, land_text, biologic_mpt


def table(rows=None):
    return {'columns': ['Cycle Index', 'Step Type', 'Voltage(V)', 'Current(mA)', 'Capacity(mAh)'],
            'rows': rows if rows is not None else [
                [1, 'CC Chg', 3, 1, 0], [1, 'CC Chg', 3.5, 1, .5], [1, 'CV Chg', 4, .5, 1],
                [1, 'CC DChg', 4, -1, 0], [1, 'CC DChg', 3.5, -1, .45], [1, 'CC DChg', 3, -1, .9]]}


class BatteryTests(unittest.TestCase):
    def test_neware_reader_table_and_metadata(self):
        raw = ('DataPoint,Cycle Index,Step Type,Current(A),Voltage(V),Capacity(Ah)\n'
               '1,1,CC Chg,0.001,3,0\n2,1,CC Chg,0.001,3.5,0.0005\n'
               '3,1,CV Chg,0.001,4,0.001\n4,1,CC DChg,-0.001,4,0\n'
               '5,1,CC DChg,-0.001,3.5,0.00045\n6,1,CC DChg,-0.001,3,0.0009\n').encode()
        dataset = neware_text.read(raw, 'neware.csv')
        for source in (dataset, dataset['blocks'][0], to_table(dataset)):
            result = analyze(source, selected_cycles=[1])
            self.assertAlmostEqual(result['cycles'][0]['charge_capacity'], 1)
            self.assertAlmostEqual(result['cycles'][0]['discharge_capacity'], .9)
            self.assertAlmostEqual(result['cycles'][0]['coulombic_efficiency_pct'], 90)
            self.assertEqual(result['capacity_unit'], 'mAh')
            self.assertTrue(any('missing_active_mass' in w for w in result['warnings']))

    def test_land_reader_x_is_time_and_separate_capacities(self):
        raw = ('channel_index,cycle_index,test_time_s,current_A,voltage_V,charge_capacity_Ah,discharge_capacity_Ah\n'
               '1,1,0,0.001,3,0,0\n1,1,1,0.001,3.5,0.0005,0\n'
               '1,1,2,0.001,4,0.001,0\n1,1,3,-0.001,4,0.001,0\n'
               '1,1,4,-0.001,3.5,0.001,0.0004\n1,1,5,-0.001,3,0.001,0.0008\n').encode()
        dataset = land_text.read(raw, 'land.csv')
        for source in (dataset['blocks'][0], to_table(dataset)):
            normalized = normalize_table(source)
            roles = {c['role']: c['name'] for c in normalized['columns'] if c['role']}
            self.assertIn('test_time', roles['time'])
            self.assertIn('charge_capacity', roles['charge_capacity'])
            result = analyze(source, selected_cycles=[1])
            self.assertAlmostEqual(result['cycles'][0]['discharge_capacity'], .8)
            self.assertEqual(result['voltage_capacity'][0]['capacity'], [0, .5, 1])

    def test_biologic_cycling_semantics_and_existing_eis_boundary(self):
        # Cycling MPT columns can be supplied as a table; the existing reader is EIS-only.
        headers = ['cycle number', 'time/s', 'Ewe/V', '<I>/mA', 'Q charge/mAh', 'Q discharge/mAh']
        columns = [{'name': name, 'quantity': biologic_mpt._quantity_unit(name)[0].lower(),
                    'unit': biologic_mpt._quantity_unit(name)[1], 'role': 'aux'} for name in headers]
        data = {'columns': columns, 'rows': [
            [0, 0, 3, 1, 0, 0], [0, 1, 3.5, 1, .5, 0], [0, 2, 4, 1, 1, 0],
            [0, 3, 4, -1, 1, 0], [0, 4, 3.5, -1, 1, .4], [0, 5, 3, -1, 1, .8]]}
        result = analyze(data, selected_cycles=[0])
        self.assertEqual(result['reference_cycle'], 0)
        self.assertAlmostEqual(result['cycles'][0]['coulombic_efficiency_pct'], 80)
        eis = biologic_mpt.read(b'EC-Lab BioLogic\ntime/s\tRe(Z)/Ohm\t-Im(Z)/Ohm\n0\t1\t2\n', 'eis.mpt')
        with self.assertRaisesRegex(ValueError, 'capacity or current and time'):
            analyze(eis)

    def test_mass_and_already_specific(self):
        absolute = analyze(table(), active_mass_mg=5, selected_cycles=[1])
        self.assertEqual(absolute['capacity_unit'], 'mAh g⁻¹')
        self.assertEqual(absolute['cycles'][0]['charge_capacity'], 200)
        self.assertEqual(absolute['cycles'][0]['discharge_capacity'], 180)
        data = table()
        data['columns'][-1] = 'Capacity(mAh/g)'
        for mass in (None, 5):
            result = analyze(data, active_mass_mg=mass, selected_cycles=[1])
            self.assertEqual(result['capacity_unit'], 'mAh g⁻¹')
            self.assertEqual(result['cycles'][0]['charge_capacity'], 1)
            self.assertFalse(any('missing_active_mass' in w for w in result['warnings']))
        with self.assertRaisesRegex(ValueError, 'positive'):
            analyze(table(), active_mass_mg=0)

    def test_specific_measurement_and_integral_use_branch_units(self):
        for measured_branch in ('charge', 'discharge'):
            with self.subTest(measured_branch=measured_branch):
                data = {'columns': ['Cycle', 'State', 'Voltage(V)', 'Current(mA)', 'Time(s)',
                                    measured_branch + '_capacity(mAh/g)'],
                        'rows': [[1, 'charge', 3, 1, 0, None],
                                 [1, 'charge', 3.5, 1, 1800, None],
                                 [1, 'charge', 4, 1, 3600, None],
                                 [1, 'discharge', 4, -1, 3600, None],
                                 [1, 'discharge', 3.5, -1, 5400, None],
                                 [1, 'discharge', 3, -1, 7200, None]]}
                measured_rows = [r for r in data['rows'] if r[1] == measured_branch]
                for row, capacity in zip(measured_rows, (0, 50, 100)):
                    row[-1] = capacity
                result = analyze(data, active_mass_mg=10, selected_cycles=[1])
                self.assertEqual(result['capacity_unit'], 'mAh g⁻¹')
                self.assertEqual(result['cycles'][0]['charge_capacity'], 100)
                self.assertEqual(result['cycles'][0]['discharge_capacity'], 100)
                self.assertEqual(result['cycles'][0]['coulombic_efficiency_pct'], 100)
                for curve in result['voltage_capacity']:
                    self.assertEqual(curve['capacity'], [0, 50, 100])
                self.assertEqual(len(result['voltage_capacity']), 2)
                self.assertEqual(len(result['dq_dv']), 2)
                for derivative in result['dq_dv']:
                    expected = 100 if derivative['branch'] == 'charge' else -100
                    np.testing.assert_allclose(derivative['dq_dv'][4:-4], expected, atol=1e-9)
                    self.assertEqual(derivative['capacity_unit'], 'mAh g⁻¹')
                result = analyze(data, selected_cycles=[1])
                integrated_branch = 'discharge' if measured_branch == 'charge' else 'charge'
                self.assertEqual(result['cycles'][0][measured_branch + '_capacity'], 100)
                self.assertIsNone(result['cycles'][0][integrated_branch + '_capacity'])
                self.assertIsNone(result['cycles'][0]['coulombic_efficiency_pct'])
                self.assertEqual([c['branch'] for c in result['voltage_capacity']], [measured_branch])
                self.assertEqual(result['voltage_capacity'][0]['capacity'], [0, 50, 100])
                self.assertEqual([c['branch'] for c in result['dq_dv']], [measured_branch])
                self.assertEqual(result['capacity_unit'], 'mAh g⁻¹')
                self.assertTrue(any('missing_active_mass' in w and integrated_branch in w
                                    and 'cannot convert' in w for w in result['warnings']))
                if integrated_branch == 'discharge':
                    self.assertIsNone(result['reference_cycle'])
                    self.assertIsNone(result['cycles'][0]['retention_pct'])
                json.dumps(result, allow_nan=False)

    def test_missing_physical_units_rejected_and_explicit_units_resolved(self):
        for role, unit in [('voltage', 'V'), ('current', 'mA'), ('time', 's'),
                           ('capacity', 'mAh'), ('charge_capacity', 'mAh/g'),
                           ('discharge_capacity', 'Ah')]:
            with self.subTest(role=role):
                data = {'columns': [role], 'rows': [[1]]}
                with self.assertRaisesRegex(ValueError, 'missing physical unit for ' + role):
                    normalize_table(data)
                overridden = normalize_table(data, units={role: unit})
                metadata = normalize_table({'columns': [{'name': role, 'unit': unit}], 'rows': [[1]]})
                header = normalize_table({'columns': [role + '(' + unit + ')'], 'rows': [[1]]})
                self.assertEqual(overridden['rows'], metadata['rows'])
                self.assertEqual(header['rows'], metadata['rows'])
                self.assertEqual(overridden['columns'][0]['unit'], metadata['columns'][0]['unit'])
        with self.assertRaisesRegex(ValueError, 'missing physical unit'):
            analyze({'columns': ['Cycle', 'State', 'Voltage', 'Capacity'],
                     'rows': [[1, 'charge', 3, 0], [1, 'charge', 4, 2]]})
        for role, name in [('time', 'records'), ('voltage', 'signalV'),
                           ('current', 'signalA'), ('capacity', 'signalAh')]:
            with self.subTest(role=role, name=name):
                with self.assertRaisesRegex(ValueError, 'missing physical unit'):
                    normalize_table({'columns': [{'name': name, 'role': role}], 'rows': [[1]]})

    def test_capacity_and_integral_analysis_without_voltage(self):
        data = {'columns': ['Cycle', 'State', 'Capacity(mAh)'], 'rows': [
            [1, 'charge', 0], [1, 'charge', 2], [1, 'discharge', 0], [1, 'discharge', 1.8],
            [2, 'charge', 0], [2, 'charge', 2], [2, 'discharge', 0], [2, 'discharge', 1.6]]}
        result = analyze(data, selected_cycles=[1, 2])
        self.assertEqual(result['cycles'][0]['charge_capacity'], 2)
        self.assertEqual(result['cycles'][0]['discharge_capacity'], 1.8)
        self.assertEqual(result['cycles'][0]['coulombic_efficiency_pct'], 90)
        self.assertAlmostEqual(result['cycles'][1]['retention_pct'], 100 * 1.6 / 1.8)
        self.assertEqual(result['reference_cycle'], 1)
        self.assertEqual(result['voltage_capacity'], [])
        self.assertEqual(result['dq_dv'], [])
        self.assertTrue(any('missing_voltage' in w for w in result['warnings']))
        integrated = {'columns': ['Cycle', 'State', 'Current(mA)', 'Time(s)'], 'rows': [
            [1, 'charge', 1, 0], [1, 'charge', 1, 3600],
            [1, 'discharge', -1, 3600], [1, 'discharge', -1, 7200]]}
        result = analyze(integrated, selected_cycles=[1])
        self.assertEqual(result['cycles'][0]['charge_capacity'], 1)
        self.assertEqual(result['cycles'][0]['discharge_capacity'], 1)
        self.assertEqual(result['cycles'][0]['coulombic_efficiency_pct'], 100)
        self.assertEqual(result['voltage_capacity'], [])
        self.assertEqual(result['dq_dv'], [])
        self.assertTrue(any('missing_voltage' in w for w in result['warnings']))

    def test_units_and_clock(self):
        data = {'columns': ['t', 'v', 'i', 'q'], 'rows': [['01:02:03', 3500, .002, .01]]}
        result = normalize_table(data, column_roles={'time': 0, 'voltage': 1, 'current': 2, 'capacity': 3},
                                 units={'time': 'HH:MM:SS', 'voltage': 'mV', 'current': 'A', 'capacity': 'Ah'})
        self.assertEqual(result['rows'], [[3723, 3.5, 2, 10]])
        for unit, value in [('min', 120), ('h', 7200)]:
            self.assertEqual(normalize_table({'columns': ['Time'], 'rows': [[2]]}, units={'time': unit})['rows'][0][0], value)

    def test_chinese_columns_states_and_explicit_metadata_roles(self):
        data = {'columns': ['循环序号', '工步状态', '电压(mV)', '电流(mA)', '容量(mAh)'],
                'rows': [[1, '充电', 3000, -1, 0], [1, '充电', 4000, -1, 1],
                         [1, '静置', 4000, 99, 99], [1, '放电', 4000, 1, 0], [1, '放电', 3000, 1, .8]]}
        result = analyze(data, selected_cycles=[1])
        self.assertEqual(result['cycles'][0]['coulombic_efficiency_pct'], 80)
        self.assertEqual(result['voltage_capacity'][0]['voltage_v'], [3, 4])
        data = table()
        data['columns'][2] = {'name': 'signal', 'role': 'voltage', 'unit': 'V'}
        data['columns'][3] = {'name': 'Voltage(V)', 'role': 'current', 'unit': 'mA'}
        self.assertEqual(analyze(data)['cycles'][0]['charge_capacity'], 1)

    def test_missing_branch_retained_and_selected_not_replaced(self):
        result = analyze(table(table()['rows'][3:]), selected_cycles=[2])
        cycle = result['cycles'][0]
        self.assertIsNone(cycle['charge_capacity'])
        self.assertIsNone(cycle['coulombic_efficiency_pct'])
        self.assertEqual(cycle['completeness'], 'discharge_only')
        self.assertEqual(result['voltage_capacity'], [])
        self.assertTrue(any('selected_cycle_missing' in w for w in result['warnings']))
        result = analyze(table(table()['rows'][:3]), selected_cycles=[1])
        self.assertIsNone(result['reference_cycle'])
        self.assertIsNone(result['cycles'][0]['retention_pct'])
        self.assertEqual(result['cycles'][0]['completeness'], 'partial')

    def test_capacity_reset_substeps_and_nonzero_start(self):
        data = table([[1, 'charge', 3, 1, 2], [1, 'charge', 3.2, 1, 3],
                      [1, 'rest', 3.2, 0, 99], [1, 'charge', 3.3, 1, 4],
                      [1, 'charge', 3.4, 1, 0], [1, 'charge', 4, 1, .5]])
        result = analyze(data, selected_cycles=[1])
        self.assertEqual(result['cycles'][0]['charge_capacity'], 2.5)
        self.assertEqual(result['voltage_capacity'][0]['capacity'], [0, 1, 2, 2, 2.5])
        self.assertEqual(result['cycles'][0]['completeness'], 'partial')

    def test_separate_nonzero_observed_origin(self):
        data = {'columns': ['cycle', 'state', 'voltage(V)', 'charge_capacity(mAh)', 'discharge_capacity(mAh)'],
                'rows': [[1, 'charge', 3, 2, 4], [1, 'charge', 4, 3, 4],
                         [1, 'discharge', 4, 3, 4], [1, 'discharge', 3, 3, 4.8]]}
        result = analyze(data)
        self.assertEqual(result['cycles'][0]['charge_capacity'], 1)
        self.assertAlmostEqual(result['cycles'][0]['discharge_capacity'], .8)
        self.assertEqual(result['cycles'][0]['completeness'], 'partial')

    def test_integrate_only_contiguous_branch_and_time_resets(self):
        data = {'columns': ['state', 'Time(s)', 'Voltage(V)', 'Current(mA)'], 'rows': [
            ['charge', 0, 3, 1], ['charge', 3600, 3.4, 3],
            ['rest', 7200, 3.4, 100], ['charge', 10800, 3.6, 2], ['charge', 14400, 4, 2],
            ['discharge', 0, 4, -1], ['discharge', 3600, 3.5, -1],
            ['discharge', 0, 3.4, -1], ['discharge', 1800, 3, -1]]}
        result = analyze(data, selected_cycles=[1])
        self.assertEqual(result['cycles'][0]['charge_capacity'], 4)
        self.assertEqual(result['cycles'][0]['discharge_capacity'], 1.5)
        self.assertTrue(any('time_reset' in w for w in result['warnings']))

    def test_inferred_cycles_state_wins_and_rest_excluded(self):
        base = table()
        data = {'columns': base['columns'][1:], 'rows': [r[1:] for r in base['rows']] * 2}
        data['rows'][0][2] = -1  # Explicit charge overrides sign.
        data['rows'].insert(6, ['静置', 3, 999, 99])
        result = analyze(data, selected_cycles=[1, 2])
        self.assertEqual([c['cycle'] for c in result['cycles']], [1, 2])
        self.assertEqual(result['cycles'][0]['charge_capacity'], 1)
        self.assertTrue(any('inferred_cycles' in w for w in result['warnings']))

    def test_separate_capacities_identify_branch_without_current(self):
        data = {'columns': ['cycle', 'voltage(V)', 'charge_capacity(mAh)', 'discharge_capacity(mAh)'],
                'rows': [[1, 3, 0, 0], [1, 3.5, .5, 0], [1, 4, 1, 0],
                         [1, 4, 1, 0], [1, 3.5, 1, .4], [1, 3, 1, .8]]}
        result = analyze(data, selected_cycles=[1])
        self.assertEqual(result['cycles'][0]['charge_capacity'], 1)
        self.assertEqual(result['cycles'][0]['discharge_capacity'], .8)

    def test_retention_ce_unclipped_and_rate_return(self):
        rows = []
        for cycle, current, discharged in [(1, 1, .8), (2, 1.04, .88), (3, 2, 1.1), (4, 1, .72)]:
            for r in table()['rows']:
                r = list(r)
                r[0] = cycle
                r[3] = current if r[3] > 0 else -current
                if r[1] == 'CC DChg':
                    r[4] *= discharged / .9
                rows.append(r)
        result = analyze(table(rows), selected_cycles=[])
        self.assertAlmostEqual(result['cycles'][1]['retention_pct'], 110)
        self.assertAlmostEqual(result['cycles'][2]['coulombic_efficiency_pct'], 110)
        self.assertEqual([(s['start_cycle'], s['end_cycle']) for s in result['rate_stages']], [(1, 2), (3, 3), (4, 4)])
        self.assertAlmostEqual(result['rate_stages'][0]['current_ma'], 1.02)
        self.assertTrue(all(s['c_rate'] is None for s in result['rate_stages']))
        data = table()
        data['columns'].append('C rate')
        data['rows'] = [r + [.1] for r in data['rows']]
        self.assertEqual(analyze(data)['rate_stages'][0]['c_rate'], .1)

    def test_dqdv_interpolation_smoothing_sign_and_duplicates(self):
        rows = [[1, 'charge', 3 + k / 20, 1, k / 10] for k in range(21)]
        rows.insert(11, [1, 'charge', 3.5, 1, 1])
        rows += [[1, 'discharge', 4 - k / 20, -1, k / 10] for k in range(21)]
        result = analyze(table(rows), selected_cycles=[1])
        self.assertEqual(result['dq_dv_parameters']['grid_points'], 200)
        self.assertEqual(result['dq_dv_parameters']['window'], 7)
        for branch, expected in [('charge', 2), ('discharge', -2)]:
            derivative = next(d for d in result['dq_dv'] if d['branch'] == branch)
            np.testing.assert_allclose(derivative['dq_dv'][4:-4], expected, atol=1e-10)
            self.assertEqual(len(derivative['voltage_v']), 200)
        noisy = table([[1, 'charge', 3 + k / 40, 1, k / 20 + .01 * np.sin(k * 2)] for k in range(41)])
        result = analyze(noisy, selected_cycles=[1], dq_dv={'grid_points': 101, 'window': 9})
        grid = np.linspace(3, 4, 101)
        q = np.interp(grid, [r[2] for r in noisy['rows']], [r[4] for r in noisy['rows']])
        expected = np.gradient(np.convolve(np.pad(q, (4, 4), mode='edge'), np.ones(9) / 9, mode='valid'), grid)
        np.testing.assert_allclose(result['dq_dv'][0]['dq_dv'], expected)
        self.assertEqual(result['dq_dv_parameters']['window'], 9)
        duplicate = table([[1, 'charge', 3, 1, 0], [1, 'charge', 3.5, 1, .4],
                           [1, 'charge', 3.5, 1, .6], [1, 'charge', 4, 1, 1]])
        averaged = analyze(duplicate, selected_cycles=[1], dq_dv={'window': 1})
        np.testing.assert_allclose(averaged['dq_dv'][0]['dq_dv'], 1, atol=1e-10)

    def test_too_short_degenerate_and_finite_json(self):
        result = analyze(table([[1, 'charge', 3, 1, 0], [1, 'charge', 3, 1, 1]]))
        self.assertEqual(result['dq_dv'], [])
        self.assertTrue(any('dq_dv_skipped' in w for w in result['warnings']))
        json.dumps(result, allow_nan=False)
        data = table()
        data['rows'][0][2] = float('nan')
        with self.assertRaisesRegex(ValueError, 'finite'):
            analyze(data)

    def test_ambiguity_explicit_priority_and_generic_xy_rejected(self):
        data = table()
        data['columns'].append('Ewe/V')
        data['rows'] = [r + [10] for r in data['rows']]
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            analyze(data)
        self.assertEqual(analyze(data, column_roles={'voltage': 2})['voltage_capacity'][0]['voltage_v'][0], 3)
        with self.assertRaisesRegex(ValueError, 'capacity or current and time'):
            analyze({'columns': [{'name': 'x', 'role': 'x'}, {'name': 'y', 'role': 'y'}], 'rows': [[0, 1]]})
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            analyze(data, column_roles={'voltage': 'missing'})

    def test_parameter_errors(self):
        for options in ({'window': 2}, {'window': 201}, {'grid_points': 2}, {'grid_points': 3.5}, {'method': 'other'}):
            with self.assertRaises(ValueError):
                analyze(table(), dq_dv=options)
        with self.assertRaisesRegex(ValueError, 'unit'):
            analyze(table(), units={'capacity': 'coulomb'})

    def test_actual_mcp_handler_schema_and_generated_parity(self):
        import server
        import tools_spec
        name = 'figure_battery_analyze'
        spec = tools_spec.TOOL_MAP[name]
        schema = spec['input_schema']
        self.assertEqual(set(schema['properties']), set(inspect.signature(analyze).parameters))
        self.assertEqual(schema['required'], ['table'])
        generated = json.loads(Path(__file__).with_name('tools.json').read_text(encoding='utf-8'))
        self.assertEqual(generated, tools_spec.build_tools_json())
        self.assertIs(server.HANDLERS[name], server.tool_figure_battery_analyze)
        with patch.object(server.applog, 'log'):
            response = server._handle({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                       'params': {'name': name, 'arguments': {'table': table(), 'selected_cycles': [1]}}})
            listed = server._handle({'id': 2, 'method': 'tools/list'})
            bad = server._handle({'id': 3, 'method': 'tools/call', 'params': {'name': name, 'arguments': {'table': table(), 'extra': 1}}})
        self.assertFalse(response['result']['isError'])
        payload = json.loads(response['result']['content'][0]['text'])
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['result'], analyze(table(), selected_cycles=[1]))
        self.assertTrue(bad['result']['isError'])
        self.assertEqual(next(t for t in listed['result']['tools'] if t['name'] == name)['inputSchema'], schema)


if __name__ == '__main__':
    unittest.main()
