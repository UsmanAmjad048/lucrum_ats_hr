# Copyright (c) 2018, Lucrumerp Pvt. Ltd. and contributors
# For license information, please see license.txt

import itertools
import datetime
import re
import time
import operator

import ducky
from ducky import _

from ducky.utils import cint, get_datetime, get_time, getdate, get_site_id
from lucrum.buying.doctype.supplier_scorecard.supplier_scorecard import daterange
from lucrum.setup.doctype.holiday_list.holiday_list import is_holiday
from hrms.hr.doctype.shift_assignment.shift_assignment import get_employee_shift
from hrms.hr.doctype.attendance.attendance import mark_attendance
from hrms.hr.doctype.employee_checkin.employee_checkin import (
	calculate_working_hours,
	skip_attendance_in_checkins,
	mark_attendance_and_link_log
)

from hrms.hr.doctype.shift_type.shift_type import ShiftType
from lucrum_payroll.custom.employee_checkin_custom import get_day_wise_shift_timing


class ShiftTypeOverride(ShiftType):
	def __init__(self, *args, **kwargs):
		super(ShiftType, self).__init__(*args, **kwargs)


	# ============================================================================
	# IMPROVED SHIFT TYPE CORRECTION METHOD
	# ============================================================================

	def correct_attendance_improved(self, last_sync_of_checkin=None, days=4, from_date=None, to_date=None):
		"""
		Improved attendance correction that properly handles:
		1. Shift assignments for specific dates
		2. Employee default shifts when no assignment
		3. Night shift vs day shift timing logic
		4. Proper date-wise checkin filtering
		5. Marks ABSENT when no checkins found
		6. Respects begin_check_in_before and allow_check_out_after buffers
		"""
		ducky.log_error(f"=== Starting Improved Correction for Shift: {self.name} ===")
		
		# ===== STEP 1: Determine Date Range =====
		if from_date and to_date:
			start_date = getdate(from_date)
			end_date = getdate(to_date)
		elif from_date:
			start_date = getdate(from_date)
			end_date = start_date + datetime.timedelta(days=days)
		elif last_sync_of_checkin:
			end_date = getdate(last_sync_of_checkin)
			start_date = end_date - datetime.timedelta(days=days)
		else:
			end_date = datetime.date.today()
			start_date = end_date - datetime.timedelta(days=days)
		
		ducky.log_error(f"Date Range: {start_date} to {end_date}")
		
		# ===== STEP 2: Get Shift Properties =====
		is_night_shift = self.is_night_shift if hasattr(self, 'is_night_shift') else False
		shift_start_time = get_time(self.start_time)
		shift_end_time = get_time(self.end_time)
		
		# Get buffer times (in minutes)
		begin_buffer = getattr(self, 'begin_check_in_before_shift_start_time', 0) or 0
		end_buffer = getattr(self, 'allow_check_out_after_shift_end_time', 0) or 0
		
		ducky.log_error(f"Shift Type: {'NIGHT' if is_night_shift else 'DAY'}")
		ducky.log_error(f"Shift Timing: {shift_start_time} to {shift_end_time}")
		ducky.log_error(f"Buffers: Start -{begin_buffer}min, End +{end_buffer}min")
		
		# ===== STEP 3: Fetch All Relevant Checkins =====
		checkin_start_datetime = datetime.datetime.combine(start_date, datetime.time.min)
		if is_night_shift:
			# Adjust for begin buffer
			checkin_start_datetime = datetime.datetime.combine(start_date, shift_start_time) - datetime.timedelta(minutes=begin_buffer)
			# Adjust for end buffer
			checkin_end_datetime = datetime.datetime.combine(
				end_date + datetime.timedelta(days=1), 
				shift_end_time
			) + datetime.timedelta(minutes=end_buffer)
		else:
			checkin_end_datetime = datetime.datetime.combine(
				end_date + datetime.timedelta(days=1), 
				datetime.time.max
			)
		
		ducky.log_error(f"Fetching checkins from {checkin_start_datetime} to {checkin_end_datetime}")
		
		all_checkins = ducky.get_all(
			"Employee Checkin",
			fields=[
				"name", "employee", "log_type", "time", "shift",
				"shift_start", "shift_end", "shift_actual_start", "shift_actual_end",
				"device_id", "skip_auto_attendance", "attendance"
			],
			filters={
				"time": ("between", [checkin_start_datetime, checkin_end_datetime]),
				"skip_auto_attendance": 0
			},
			order_by="employee, time"
		)
		
		ducky.log_error(f"Total checkins fetched: {len(all_checkins)}")
		
		# ===== STEP 4: Get All Employees with This Shift =====
		# Get employees who have this shift assigned OR as default shift
		employees_to_process = get_employees_for_shift(self.name, start_date, end_date)
		ducky.log_error(f"Total employees to process: {len(employees_to_process)}")
		
		# ===== STEP 5: Group Checkins by Employee =====
		from itertools import groupby
		checkins_by_employee = {}
		for emp_id, emp_checkins in groupby(all_checkins, key=lambda x: x['employee']):
			checkins_by_employee[emp_id] = list(emp_checkins)
		
		processed_count = 0
		error_count = 0
		
		# ===== STEP 6: Process Each Employee =====
		for employee_id in employees_to_process:
			emp_checkins_list = checkins_by_employee.get(employee_id, [])
			
			try:
				# Process Each Date for This Employee
				current_date = start_date
				while current_date <= end_date:
					
					# Check if employee has shift assignment for this date
					shift_assignment = get_employee_shift_for_date(employee_id, current_date)
					
					# Determine which shift applies to this date
					if shift_assignment and shift_assignment.get('shift_type'):
						assigned_shift_name = shift_assignment['shift_type']['name']
						assigned_shift = shift_assignment['shift_type']
					else:
						# Use employee's default shift
						assigned_shift_name = ducky.db.get_value("Employee", employee_id, "default_shift")
						if not assigned_shift_name:
							current_date += datetime.timedelta(days=1)
							continue
						assigned_shift = ducky.get_cached_doc('Shift Type', assigned_shift_name)
					
					# Only process if this shift matches the correction shift
					if assigned_shift_name != self.name:
						current_date += datetime.timedelta(days=1)
						continue
					
					# Get shift timing details with buffers
					assigned_is_night = getattr(assigned_shift, 'is_night_shift', False)
					assigned_start_time = get_time(assigned_shift.start_time)
					assigned_end_time = get_time(assigned_shift.end_time)
					assigned_begin_buffer = getattr(assigned_shift, 'begin_check_in_before_shift_start_time', 0) or 0
					assigned_end_buffer = getattr(assigned_shift, 'allow_check_out_after_shift_end_time', 0) or 0
					
					# Filter Checkins for This Specific Date & Shift
					date_checkins = filter_checkins_for_date_and_shift(
						emp_checkins_list,
						current_date,
						assigned_start_time,
						assigned_end_time,
						assigned_is_night,
						assigned_begin_buffer,
						assigned_end_buffer
					)
					
					# IMPORTANT: Process even if no checkins (mark Absent)
					if date_checkins:
						ducky.log_error(f"Employee: {employee_id}, Date: {current_date}, Checkins: {len(date_checkins)}")
					else:
						ducky.log_error(f"Employee: {employee_id}, Date: {current_date}, NO CHECKINS - Marking Absent")
					
					# Calculate Attendance (will return Absent if no checkins)
					attendance_result = calculate_attendance_for_shift(
						date_checkins,
						assigned_shift,
						current_date
					)
					
					# Mark/Update Attendance
					mark_or_update_attendance(
						employee_id,
						current_date,
						attendance_result,
						date_checkins,
						assigned_shift_name
					)
					
					processed_count += 1
					current_date += datetime.timedelta(days=1)
					
			except Exception as emp_error:
				ducky.log_error(f"Error processing employee {employee_id}: {str(emp_error)}")
				error_count += 1
		
		ducky.log_error(f"=== Correction Complete: Processed {processed_count}, Errors: {error_count} ===")
		ducky.db.commit()


	def validate(self):
		if self.working_hours_threshold_for_short_day:
			if self.working_hours_threshold_for_half_day and self.working_hours_threshold_for_half_day < self.working_hours_threshold_for_short_day:
				ducky.throw(ducky._("Working Hour Threshhold for <b>Short Day</b> cannot be greater than Working Hour Threshhold for <b>Half Day</b>"))
			if self.working_hours_threshold_for_absent and self.working_hours_threshold_for_absent > self.working_hours_threshold_for_short_day:
				ducky.throw(ducky._(
					"Working Hour Threshhold for <b>Short Day</b> cannot be less than Working Hour Threshhold for <b>Absent</b>"))
		if self.working_hours_threshold_for_half_day:
			if self.working_hours_threshold_for_short_day:
				if self.working_hours_threshold_for_half_day < self.working_hours_threshold_for_short_day:
					ducky.throw(ducky._(
						"Working Hour Threshhold for <b>Short Day</b> cannot be greater than Working Hour Threshhold for <b>Half Day</b>"))
				elif self.working_hours_threshold_for_absent and self.working_hours_threshold_for_absent > self.working_hours_threshold_for_half_day:
					ducky.throw(ducky._(
						"Working Hour Threshhold for <b>Half Day</b> cannot be less than Working Hour Threshhold for <b>Absent</b>"))
			if self.working_hours_threshold_for_partially_present_day:
				if self.working_hours_threshold_for_partially_present_day < self.working_hours_threshold_for_half_day:
					ducky.throw(ducky._(
						"Working Hour Threshhold for <b>Half Day</b> cannot be greater than Working Hour Threshhold for <b>Partially Present Day</b>"))
				if self.working_hours and self.working_hours < self.working_hours_threshold_for_partially_present_day:
					ducky.throw(ducky._(
						"Working Hour Threshhold for <b>Shift Working Hours</b> cannot be less than Working Hour Threshhold for <b>Partially Present Day</b>"))

	def is_night_shift_enabled(self, employee=None):
		"""Check if night shift is enabled for this shift type or employee's default shift"""
		# First check if this shift type has is_night_shift enabled
		if hasattr(self, 'is_night_shift') and self.is_night_shift:
			return True
		
		# If employee provided, check their default shift
		if employee:
			default_shift = ducky.db.get_value("Employee", employee, "default_shift")
			if default_shift:
				return ducky.db.get_value("Shift Type", default_shift, "is_night_shift") or False
		
		return False

	def get_employee_shift_for_checkin(self, employee, checkin_time):
		"""Get the shift that should be used for this checkin - handles shift changes properly"""
		# Try to get shift from shift assignment
		shift_details = get_employee_shift(employee, checkin_time, consider_default_shift=False)
		
		if shift_details and shift_details.get('shift_type'):
			return shift_details.get('shift_type').get('name')
		
		# Fallback to employee default shift
		default_shift = ducky.db.get_value("Employee", employee, "default_shift")
		return default_shift

	def get_night_shift_logs(self, employee, attendance_date, all_logs):
		"""
		For night shifts, group logs that belong to same shift period
		Night shift spans from start_date evening to next day morning
		"""
		if not self.is_night_shift_enabled(employee):
			return all_logs
		
		shift_start_time = get_time(self.start_time)
		shift_end_time = get_time(self.end_time)
		
		night_shift_logs = []
		
		for log in all_logs:
			log_time = get_time(log.time)
			log_date = log.time.date()
			
			# For night shift: Check if log belongs to this shift's timeframe
			# Evening of attendance_date (after shift start) OR morning of next day (before shift end)
			if log_date == attendance_date and log_time >= shift_start_time:
				night_shift_logs.append(log)
			elif log_date == attendance_date + datetime.timedelta(days=1) and log_time <= shift_end_time:
				night_shift_logs.append(log)
		
		return night_shift_logs

	def get_employee_checkins(self, last_sync_of_checkin=None, error_in_attendance=0) -> list[dict]:
		"""Modified to handle night shift checkins properly"""
		base_filters = {
			"skip_auto_attendance": 0,
			"error_in_attendance": error_in_attendance,
			"attendance": ("is", "not set"),
			"time": (">=", self.process_attendance_after),
		}
		
		# For night shifts, extend the time range to capture next day morning logs
		if hasattr(self, 'is_night_shift') and self.is_night_shift:
			extended_last_sync = get_datetime(last_sync_of_checkin) + datetime.timedelta(hours=12)
			base_filters["time"] = ("<=", extended_last_sync)
			# Don't filter by shift for night shifts - we'll filter by shift assignment/default shift
		else:
			base_filters["shift_actual_end"] = ("<", last_sync_of_checkin)
			base_filters["shift"] = self.name
		
		logs = ducky.get_all(
			"Employee Checkin",
			fields=[
				"name", "employee", "log_type", "time", "shift",
				"shift_start", "shift_end", "shift_actual_start", "shift_actual_end",
				"device_id",
			],
			filters=base_filters,
			order_by="employee,time",
			limit_page_length=0
		)
		
		# For night shifts, filter logs based on shift assignment or default shift
		if hasattr(self, 'is_night_shift') and self.is_night_shift:
			filtered_logs = []
			for log in logs:
				# Check if this log's shift OR employee's default shift matches this night shift
				if log.get('shift') == self.name:
					filtered_logs.append(log)
				else:
					emp_default_shift = ducky.db.get_value("Employee", log.get('employee'), "default_shift")
					if emp_default_shift == self.name:
						filtered_logs.append(log)
			return filtered_logs
		
		return logs

	def mark_attendance_of_shift(self, logs, last_sync_of_checkin):
		"""Modified to handle night shift attendance marking"""
		ducky.log_error(f"Marking attendance for logs upto {last_sync_of_checkin}")
		inserts = 0
		
		processed_dates = set()
		
		# Group logs by employee
		for key, group in itertools.groupby(logs, key=lambda x: x["employee"]):
			employee_id = key
			employee_logs = list(group)
			
			# For night shift, we need special grouping logic
			if self.is_night_shift_enabled(employee_id):
				# Group night shift logs by shift date (evening start date)
				night_shift_groups = self._group_night_shift_logs_by_date(employee_logs, employee_id)
				
				for attendance_date, single_shift_logs in night_shift_groups.items():
					date_key = (employee_id, attendance_date)
					if date_key in processed_dates:
						continue
					processed_dates.add(date_key)
					
					employee = ducky.get_cached_doc('Employee', employee_id)
					if employee.status != "Active" and employee.default_shift is None:
						continue

					if not self.should_mark_attendance(employee_id, attendance_date):
						continue
					if employee.date_of_joining > attendance_date:
						continue

					single_shift_logs.sort(key=operator.itemgetter('time'))
					
					# Get attendance with night shift calculation
					(
						attendance_status,
						working_hours,
						late_entry,
						early_exit,
						in_time,
						out_time,
					) = self.get_attendance_for_night_shift(single_shift_logs, employee_id)

					mark_attendance_and_link_log(
						single_shift_logs,
						attendance_status,
						attendance_date,
						working_hours,
						late_entry,
						early_exit,
						in_time,
						out_time,
						self.name,
					)

					inserts += 1
			else:
				# Regular day shift processing
				for shift_key, shift_group in itertools.groupby(employee_logs, key=lambda x: x["shift_start"]):
					single_shift_logs = list(shift_group)
					shift_start_datetime = shift_key
					attendance_date = shift_start_datetime.date()
					
					date_key = (employee_id, attendance_date)
					if date_key in processed_dates:
						continue
					processed_dates.add(date_key)
					
					employee = ducky.get_cached_doc('Employee', employee_id)
					if employee.status != "Active" and employee.default_shift is None:
						continue

					if not self.should_mark_attendance(employee_id, attendance_date):
						continue
					if employee.date_of_joining > attendance_date:
						continue

					single_shift_logs.sort(key=operator.itemgetter('time'))
					
					(
						attendance_status,
						working_hours,
						late_entry,
						early_exit,
						in_time,
						out_time,
					) = self.get_attendance(single_shift_logs)

					mark_attendance_and_link_log(
						single_shift_logs,
						attendance_status,
						attendance_date,
						working_hours,
						late_entry,
						early_exit,
						in_time,
						out_time,
						self.name,
					)

					inserts += 1

			if inserts >= 500:
				inserts = 0
				ducky.db.commit()
				time.sleep(1)
				
		ducky.db.commit()
		time.sleep(1)
		
		for employee in self.get_assigned_employee(self.process_attendance_after, True):
			try:
				self.mark_absent_for_dates_with_no_attendance(employee)
			except Exception as err:
				ducky.log_error(f"Failed to mark absent for {employee}", str(err))
		ducky.db.commit()
		time.sleep(1)

	def _group_night_shift_logs_by_date(self, logs, employee_id):
		"""Group night shift logs by the shift start date (evening date)"""
		shift_start_time = get_time(self.start_time)
		shift_end_time = get_time(self.end_time)
		
		grouped_logs = {}
		
		for log in logs:
			log_time = get_time(log.time)
			log_datetime = get_datetime(log.time)
			log_date = log_datetime.date()
			
			# Determine which shift date this log belongs to
			if log_time >= shift_start_time:
				# Evening log - belongs to today's shift
				shift_date = log_date
			else:
				# Morning log - belongs to yesterday's shift
				shift_date = log_date - datetime.timedelta(days=1)
			
			if shift_date not in grouped_logs:
				grouped_logs[shift_date] = []
			grouped_logs[shift_date].append(log)
		
		return grouped_logs

	def get_attendance_for_night_shift(self, logs, employee=None):
		"""Special attendance calculation for night shifts"""
		if not self.is_night_shift_enabled(employee):
			return self.get_attendance(logs)
		
		late_entry = early_exit = False
		
		# Calculate working hours for night shift
		total_working_hours, in_time, out_time = self.calculate_night_shift_hours(logs)
		
		# Apply hours deduction if any
		hours_deduction = self.get_hours_deduction(total_working_hours, in_time, out_time)
		total_working_hours -= hours_deduction
		
		# Ensure non-negative hours
		if total_working_hours < 0:
			total_working_hours = 0
		
		# Check grace periods for night shift
		if logs and len(logs) > 0:
			# Get shift timings
			shift_start_time = get_time(self.start_time)
			shift_end_time = get_time(self.end_time)
			
			# Build proper shift start/end datetime for night shift
			first_log_date = get_datetime(logs[0].time).date()
			first_log_time = get_time(logs[0].time)
			
			# Determine shift start datetime
			if first_log_time >= shift_start_time:
				# Evening log
				shift_start = datetime.datetime.combine(first_log_date, datetime.datetime.min.time()) + datetime.timedelta(
					hours=shift_start_time.hour, minutes=shift_start_time.minute, seconds=shift_start_time.second
				)
				shift_end = datetime.datetime.combine(
					first_log_date + datetime.timedelta(days=1), datetime.datetime.min.time()
				) + datetime.timedelta(
					hours=shift_end_time.hour, minutes=shift_end_time.minute, seconds=shift_end_time.second
				)
			else:
				# Morning log (next day)
				shift_start = datetime.datetime.combine(
					first_log_date - datetime.timedelta(days=1), datetime.datetime.min.time()
				) + datetime.timedelta(
					hours=shift_start_time.hour, minutes=shift_start_time.minute, seconds=shift_start_time.second
				)
				shift_end = datetime.datetime.combine(first_log_date, datetime.datetime.min.time()) + datetime.timedelta(
					hours=shift_end_time.hour, minutes=shift_end_time.minute, seconds=shift_end_time.second
				)
			
			# Check late entry
			if (
				cint(self.enable_entry_grace_period)
				and in_time
				and in_time > shift_start + datetime.timedelta(minutes=cint(self.late_entry_grace_period))
			):
				late_entry = True

			# Check early exit
			if (
				cint(self.enable_exit_grace_period)
				and out_time
				and out_time < shift_end - datetime.timedelta(minutes=cint(self.early_exit_grace_period))
			):
				early_exit = True

		# Determine attendance status based on working hours
		if (
			self.working_hours_threshold_for_absent
			and total_working_hours < self.working_hours_threshold_for_absent
		):
			return "Absent", total_working_hours, late_entry, early_exit, in_time, out_time

		if (
			self.working_hours_threshold_for_short_day
			and total_working_hours < self.working_hours_threshold_for_short_day
		):
			return "Short Day", total_working_hours, late_entry, early_exit, in_time, out_time

		if (
			self.working_hours_threshold_for_half_day
			and total_working_hours < self.working_hours_threshold_for_half_day
		):
			return "Half Day", total_working_hours, late_entry, early_exit, in_time, out_time

		if (
			self.working_hours_threshold_for_partially_present_day
			and total_working_hours < self.working_hours_threshold_for_partially_present_day
		):
			return "Partially Present", total_working_hours, late_entry, early_exit, in_time, out_time

		return "Present", total_working_hours, late_entry, early_exit, in_time, out_time

	def calculate_night_shift_hours(self, logs):
		"""Calculate working hours for night shift - handles cross-day properly"""
		if not logs:
			return 0, None, None
		
		# Sort logs by time
		sorted_logs = sorted(logs, key=lambda x: get_datetime(x.time if hasattr(x, 'time') else x.get('time')))
		
		# Get first check-in and last check-out
		in_time = get_datetime(sorted_logs[0].time if hasattr(sorted_logs[0], 'time') else sorted_logs[0].get('time'))
		out_time = get_datetime(sorted_logs[-1].time if hasattr(sorted_logs[-1], 'time') else sorted_logs[-1].get('time'))
		
		# For night shift: if out_time appears to be "before" in_time on same calendar day,
		# it actually means out_time is next day
		shift_start_time = get_time(self.start_time)
		shift_end_time = get_time(self.end_time)
		
		in_log_time = get_time(in_time)
		out_log_time = get_time(out_time)
		
		# Check if this is a proper night shift scenario
		if in_log_time >= shift_start_time and out_log_time <= shift_end_time:
			# in_time is evening, out_time is morning of next day
			# Calculate difference normally (datetime already handles this)
			time_diff_seconds = (out_time - in_time).total_seconds()
			
			# If difference is negative, it means they're on the same day but we expected cross-day
			if time_diff_seconds < 0:
				# This shouldn't happen in night shift, but handle it
				time_diff_seconds = abs(time_diff_seconds)
		else:
			# Normal calculation
			time_diff_seconds = (out_time - in_time).total_seconds()
		
		total_hours = round(time_diff_seconds / 3600, 2)
		
		# Validate reasonable working hours (0-24 hours)
		if total_hours < 0:
			total_hours = 0
		elif total_hours > 24:
			total_hours = 24
		
		return total_hours, in_time, out_time

	def correct_attendance(self, last_sync_of_checkin=None, days=4, from_date=None, to_date=None):
		"""Corrects attendance records with night shift support"""
		ducky.log_error(f"Correcting attendance for shift: {self.name}")
		
		# Date range calculation
		if from_date:
			process_attendance_after = get_datetime(from_date)
		else:
			process_attendance_after = get_datetime(last_sync_of_checkin) - datetime.timedelta(days=days) if last_sync_of_checkin else datetime.datetime.now() - datetime.timedelta(days=days)
		
		if to_date:
			last_sync_of_checkin = get_datetime(to_date)
		elif from_date:
			last_sync_of_checkin = get_datetime(process_attendance_after) + datetime.timedelta(days=days)
		else:
			last_sync_of_checkin = get_datetime(last_sync_of_checkin) if last_sync_of_checkin else datetime.datetime.now()
		
		# For night shifts, extend range
		if hasattr(self, 'is_night_shift') and self.is_night_shift:
			last_sync_of_checkin = last_sync_of_checkin + datetime.timedelta(hours=12)
		
		ducky.log_error(f"Processing from: {process_attendance_after} to: {last_sync_of_checkin}")

		# Fetch correction logs
		correction_logs = self._fetch_correction_logs_for_night_shift(process_attendance_after, last_sync_of_checkin)
		ducky.log_error(f"Found {len(correction_logs)} correction logs")
		
		processed_count = 0
		error_count = 0
		processed_dates = set()
		
		# Night shift processing
		if hasattr(self, 'is_night_shift') and self.is_night_shift:
			# Group by employee first
			logs_by_employee = {}
			for log in correction_logs:
				emp = log.get('employee')
				if emp not in logs_by_employee:
					logs_by_employee[emp] = []
				logs_by_employee[emp].append(log)
			
			# Process each employee's logs
			for employee_id, emp_logs in logs_by_employee.items():
				# Group night shift logs by date
				grouped_logs = self._group_night_shift_logs_by_date_for_correction(emp_logs)
				
				for attendance_date, single_shift_logs in grouped_logs.items():
					date_key = (employee_id, attendance_date)
					if date_key in processed_dates:
						continue
					processed_dates.add(date_key)
					
					try:
						self._process_employee_attendance_night_shift(employee_id, attendance_date, single_shift_logs)
						processed_count += 1
					except Exception as err:
						ducky.log_error(f"Failed to process attendance for {employee_id} on {attendance_date}", err)
						error_count += 1
		else:
			# Regular day shift
			for key, group in itertools.groupby(correction_logs, key=lambda x: (x["employee"], x["shift_start"])):
				employee_id, attendance_date_obj = key
				attendance_date = attendance_date_obj.date()
				single_shift_logs = list(group)
				
				date_key = (employee_id, attendance_date)
				if date_key in processed_dates:
					continue
				processed_dates.add(date_key)
				
				try:
					self._process_employee_attendance(employee_id, attendance_date, single_shift_logs)
					processed_count += 1
				except Exception as err:
					ducky.log_error(f"Failed to process attendance for {employee_id} on {attendance_date}", err)
					error_count += 1
		
		ducky.log_error(f"Processed: {processed_count}, Errors: {error_count}")

	def _group_night_shift_logs_by_date_for_correction(self, logs):
		"""Group correction logs for night shift by shift date"""
		shift_start_time = get_time(self.start_time)
		shift_end_time = get_time(self.end_time)
		
		grouped_logs = {}
		
		for log in logs:
			log_time = get_time(get_datetime(log.get('time')))
			log_datetime = get_datetime(log.get('time'))
			log_date = log_datetime.date()
			
			# Determine shift date
			if log_time >= shift_start_time:
				shift_date = log_date
			else:
				shift_date = log_date - datetime.timedelta(days=1)
			
			if shift_date not in grouped_logs:
				grouped_logs[shift_date] = []
			grouped_logs[shift_date].append(log)
		
		return grouped_logs

	def _fetch_correction_logs_for_night_shift(self, process_attendance_after, last_sync_of_checkin):
		"""Fetch logs for correction with night shift support"""
		filters = {}
		
		# For night shifts, use time-based filtering (not shift-based)
		if hasattr(self, 'is_night_shift') and self.is_night_shift:
			filters["time"] = ("between", [process_attendance_after, last_sync_of_checkin])
		else:
			filters["shift_start"] = (">=", process_attendance_after.date())
			filters["shift_actual_end"] = ("<", last_sync_of_checkin)
			filters["shift"] = self.name
		
		logs = ducky.get_all(
			"Employee Checkin",
			fields=[
				"name", "employee", "log_type", "time", "shift",
				"shift_start", "shift_end", "shift_actual_start", "shift_actual_end",
				"device_id", "skip_auto_attendance", "attendance", "error_in_attendance"
			],
			filters=filters,
			order_by="employee,time",
		)
		
		# For night shifts, filter by shift assignment or default shift
		if hasattr(self, 'is_night_shift') and self.is_night_shift:
			filtered_logs = []
			for log in logs:
				if log.get('shift') == self.name:
					filtered_logs.append(log)
				else:
					emp_default_shift = ducky.db.get_value("Employee", log.get('employee'), "default_shift")
					if emp_default_shift == self.name:
						filtered_logs.append(log)
			return filtered_logs
		
		return logs

	def _process_employee_attendance_night_shift(self, employee_id, attendance_date, single_shift_logs):
		"""Process night shift attendance for employee"""
		employee = ducky.get_cached_doc('Employee', employee_id)
		if employee.date_of_joining > attendance_date:
			return
		
		single_shift_logs.sort(key=lambda x: get_datetime(x.get('time')))
		log_names = [log.get('name') for log in single_shift_logs]
		
		# Calculate attendance with night shift logic
		attendance_status, working_hours, late_entry, early_exit, in_time, out_time = self.get_attendance_for_night_shift(single_shift_logs, employee_id)
		
		# Get current attendance
		current_attendance = self._get_current_attendance(employee_id, attendance_date)
		
		if current_attendance:
			attendance_name, attendance_status_actual, late_entry_actual, early_exit_actual = current_attendance
			self._handle_existing_attendance(
				attendance_name, attendance_status_actual, attendance_status,
				late_entry_actual, late_entry, early_exit_actual, early_exit,
				working_hours, in_time, out_time, log_names, employee_id, attendance_date
			)
		else:
			self._create_new_attendance(
				employee, attendance_date, attendance_status, working_hours,
				late_entry, early_exit, in_time, out_time, log_names
			)

	def _process_employee_attendance(self, employee_id, attendance_date, single_shift_logs):
		"""Process attendance for a single employee"""
		employee = ducky.get_cached_doc('Employee', employee_id)
		if employee.date_of_joining > attendance_date:
			return
		
		log_names = [log.get('name') for log in single_shift_logs]
		single_shift_logs.sort(key=operator.itemgetter('time'))
		
		# Use night shift aware calculation
		if self.is_night_shift_enabled(employee_id):
			attendance_status, working_hours, late_entry, early_exit, in_time, out_time = self.get_attendance_for_night_shift(single_shift_logs, employee_id)
		else:
			attendance_status, working_hours, late_entry, early_exit, in_time, out_time = self.get_attendance(single_shift_logs)
		
		current_attendance = self._get_current_attendance(employee_id, attendance_date)
		
		if current_attendance:
			attendance_name, attendance_status_actual, late_entry_actual, early_exit_actual = current_attendance
			self._handle_existing_attendance(
				attendance_name, attendance_status_actual, attendance_status,
				late_entry_actual, late_entry, early_exit_actual, early_exit,
				working_hours, in_time, out_time, log_names, employee_id, attendance_date
			)
		else:
			self._create_new_attendance(
				employee, attendance_date, attendance_status, working_hours,
				late_entry, early_exit, in_time, out_time, log_names
			)

	def _get_current_attendance(self, employee_id, attendance_date):
		"""Get current attendance if exists"""
		try:
			return ducky.db.get_value(
				'Attendance',
				{'attendance_date': attendance_date, 'employee': employee_id, 'docstatus': 1},
				['name', 'status', 'late_entry', 'early_exit']
			)
		except:
			return None

	def _handle_existing_attendance(self, attendance_name, attendance_status_actual, attendance_status,
								late_entry_actual, late_entry, early_exit_actual, early_exit,
								working_hours, in_time, out_time, log_names, employee_id, attendance_date):
		"""Handle existing attendance updates"""
		needs_correction = (
			attendance_status_actual != attendance_status and
			attendance_status_actual not in ["On Leave", "Work From Home", "Present"] and
			attendance_status != 'Absent'
		)
		
		if needs_correction:
			self._correct_attendance_status(
				attendance_name, attendance_status, working_hours,
				late_entry_actual, late_entry, early_exit_actual, early_exit,
				in_time, out_time, log_names, employee_id, attendance_date
			)
		elif log_names:
			self._update_checkin_logs_and_times(attendance_name, log_names, in_time, out_time)

	def _correct_attendance_status(self, attendance_name, attendance_status, working_hours,
								late_entry_actual, late_entry, early_exit_actual, early_exit,
								in_time, out_time, log_names, employee_id, attendance_date):
		"""Correct attendance status by recreating record"""
		try:
			attendance_data = ducky.db.get_value('Attendance', attendance_name, 
												['employee', 'company', 'leave_type', 'shift'], as_dict=True)
			
			ducky.db.sql("DELETE FROM `tabAttendance` WHERE name = %s", (attendance_name,))
			
			new_attendance = self._create_new_attendance_record(
				attendance_data['employee'], attendance_date, attendance_status, 
				working_hours, late_entry, early_exit, in_time, out_time, 
				attendance_data['company'], attendance_data.get('leave_type'),
				attendance_data.get('shift')
			)
			
			if log_names:
				ducky.db.sql(
					"""UPDATE `tabEmployee Checkin`
					SET attendance = %s, skip_auto_attendance = 0
					WHERE name IN ({})""".format(','.join(['%s'] * len(log_names))),
					[new_attendance.name] + list(log_names)
				)
			
			ducky.db.commit()
			return new_attendance
			
		except Exception as err:
			ducky.db.rollback()
			ducky.log_error(f"Failed to correct attendance for {employee_id} on {attendance_date}", err)
			raise

	def _create_new_attendance_record(self, employee_id, attendance_date, attendance_status, 
									working_hours, late_entry, early_exit, in_time, out_time, 
									company, leave_type=None, shift=None):
		"""Create new attendance record"""
		doc_dict = {
			"doctype": "Attendance",
			"employee": employee_id,
			"attendance_date": attendance_date,
			"status": attendance_status,
			"working_hours": working_hours,
			"company": company,
			"shift": shift or self.name,
			"late_entry": late_entry,
			"early_exit": early_exit,
			"in_time": in_time,
			"out_time": out_time,
		}
		
		if leave_type:
			doc_dict["leave_type"] = leave_type
		
		attendance = ducky.get_doc(doc_dict).insert(ignore_permissions=True)
		attendance.submit()
		
		return attendance

	def _create_new_attendance(self, employee, attendance_date, attendance_status, working_hours,
							late_entry, early_exit, in_time, out_time, log_names):
		"""Create new attendance"""
		doc_dict = {
			"doctype": "Attendance",
			"employee": employee.name,
			"attendance_date": attendance_date,
			"status": attendance_status,
			"working_hours": working_hours,
			"company": employee.company,
			"shift": self.name,
			"late_entry": late_entry,
			"early_exit": early_exit,
			"in_time": in_time,
			"out_time": out_time,
		}
		
		attendance = ducky.get_doc(doc_dict).insert(ignore_permissions=True)
		attendance.submit()
		
		self._update_checkin_logs(attendance.name, log_names)
		ducky.db.commit()

	def _update_checkin_logs_and_times(self, attendance_name, log_names, in_time, out_time):
		"""Update checkin logs and times"""
		self._update_checkin_logs(attendance_name, log_names)
		
		if in_time:
			ducky.db.set_value('Attendance', attendance_name, 'in_time', in_time)
		if out_time:
			ducky.db.set_value('Attendance', attendance_name, 'out_time', out_time)
		
		ducky.db.commit()

	def _update_checkin_logs(self, attendance_name, log_names):
		"""Update checkin logs with attendance reference"""
		if log_names:
			ducky.db.sql(
				"""UPDATE `tabEmployee Checkin`
				SET attendance = %s, skip_auto_attendance = 0
				WHERE name IN %s""",
				(attendance_name, log_names),
			)

	def get_attendance(self, logs):
		"""Return attendance with night shift support"""
		# Check if night shift
		if logs and hasattr(self, 'is_night_shift') and self.is_night_shift:
			employee = logs[0].employee if hasattr(logs[0], 'employee') else logs[0].get('employee')
			return self.get_attendance_for_night_shift(logs, employee)
		
		# Regular day shift logic
		late_entry = early_exit = False
		total_working_hours, in_time, out_time = calculate_working_hours(
			logs, self.determine_check_in_and_check_out, self.working_hours_calculation_based_on
		)
		hours_deduction = self.get_hours_deduction(total_working_hours, in_time, out_time)
		total_working_hours -= hours_deduction
		
		if in_time or out_time:
			time = get_datetime(in_time if in_time else out_time)
			get_day_wise_shift_timing(self, time)

		if (
			cint(self.enable_entry_grace_period)
			and in_time
			and in_time > logs[0].shift_start + datetime.timedelta(minutes=cint(self.late_entry_grace_period))
		):
			late_entry = True

		if (
			cint(self.enable_exit_grace_period)
			and out_time
			and out_time < logs[0].shift_end - datetime.timedelta(minutes=cint(self.early_exit_grace_period))
		):
			early_exit = True

		if (
			self.working_hours_threshold_for_absent
			and total_working_hours < self.working_hours_threshold_for_absent
		):
			return "Absent", total_working_hours, late_entry, early_exit, in_time, out_time

		if (
			self.working_hours_threshold_for_short_day
			and total_working_hours < self.working_hours_threshold_for_short_day
		):
			return "Short Day", total_working_hours, late_entry, early_exit, in_time, out_time

		if (
			self.working_hours_threshold_for_half_day
			and total_working_hours < self.working_hours_threshold_for_half_day
		):
			return "Half Day", total_working_hours, late_entry, early_exit, in_time, out_time

		if (
			self.working_hours_threshold_for_partially_present_day
			and total_working_hours < self.working_hours_threshold_for_partially_present_day
		):
			return "Partially Present", total_working_hours, late_entry, early_exit, in_time, out_time

		return "Present", total_working_hours, late_entry, early_exit, in_time, out_time

	def mark_absent_for_dates_with_no_attendance(self, employee):
		"""Marks Absents for working days with no attendance"""
		start_date, end_date = self.get_start_and_end_dates(employee)

		if start_date is None:
			return

		holiday_list_name = self.get_holiday_list(employee)
		start_time = get_time(self.start_time)

		for date in daterange(getdate(start_date), getdate(end_date)):
			if is_holiday(holiday_list_name, date):
				continue

			timestamp = datetime.datetime.combine(date, start_time)
			shift_details = get_employee_shift(employee, timestamp, True)

			if shift_details and shift_details.shift_type.name == self.name:
				attendance = mark_attendance(employee, date, "Absent", self.name)
				if attendance:
					try:
						last_synch = str(self.last_sync_of_checkin)
					except:
						last_synch = ''
					ducky.get_doc(
						{
							"doctype": "Comment",
							"comment_type": "Comment",
							"reference_doctype": "Attendance",
							"reference_name": attendance,
							"content": ducky._(f"Employee marked Absent - missing checkins. Last Sync: {last_synch}"),
						}
					).insert(ignore_permissions=True)

	def get_hours_deduction(self, total_working_hours, in_time, out_time):
		"""Calculate hours deduction based on shift policy"""
		hours_deduction = {}
		hours_to_deduct = 0
		
		for shift_policy in self.shift_type_policy:
			if shift_policy.actions == "Hours Deduction":
				hours_deduction[shift_policy.hours] = shift_policy.as_dict()
		
		if hours_deduction:
			for hour_to_deduct in sorted(list(hours_deduction.keys()), reverse=True):
				from_time = get_time(hours_deduction[hour_to_deduct].get('from_time'))
				if get_time(in_time) > from_time:
					return hour_to_deduct
		
		return hours_to_deduct


def handle_attendance_exception(log_names: list, error_message: str):
	skip_attendance_in_checkins(log_names)
	add_error_attendance_in_checkins(log_names)
	add_comment_in_checkins(log_names, error_message)


def add_comment_in_checkins(log_names, error_message):
	for name in log_names:
		ducky.get_doc(
			{
				"doctype": "Comment",
				"comment_type": "Comment",
				"reference_doctype": "Employee Checkin",
				"reference_name": name,
				"content": error_message,
			}
		).insert(ignore_permissions=True)


def add_error_attendance_in_checkins(log_names: list):
	EmployeeCheckin = ducky.qb.DocType("Employee Checkin")
	(
		ducky.qb.update(EmployeeCheckin)
		.set("error_in_attendance", 1)
		.where(EmployeeCheckin.name.isin(log_names))
	).run()



def get_employees_for_shift(shift_name, start_date, end_date):
    """Get all employees who have this shift (assigned or default)"""
    employees = set()
    
    # 1. Get employees with this as default shift
    default_shift_employees = ducky.db.get_all(
        "Employee",
        filters={"default_shift": shift_name, "status": "Active"},
        pluck="name"
    )
    employees.update(default_shift_employees)
    
    # 2. Get employees with shift assignments in this date range
    assigned_employees = ducky.db.sql("""
        SELECT DISTINCT employee
        FROM `tabShift Assignment`
        WHERE shift_type = %(shift)s
        AND docstatus = 1
        AND (
            (start_date <= %(end_date)s AND (end_date IS NULL OR end_date >= %(start_date)s))
        )
    """, {'shift': shift_name, 'start_date': start_date, 'end_date': end_date}, as_dict=True)
    
    employees.update([emp['employee'] for emp in assigned_employees])
    
    return list(employees)


def get_employee_shift_for_date(employee, for_date):
    """Get shift assignment for a specific date"""
    try:
        timestamp = datetime.datetime.combine(for_date, datetime.time(12, 0))
        return get_employee_shift(employee, timestamp, consider_default_shift=False)
    except:
        return None


def filter_checkins_for_date_and_shift(checkins, shift_date, shift_start_time, shift_end_time, 
                                       is_night_shift, begin_buffer_minutes=0, end_buffer_minutes=0):
    """
    Filter checkins that belong to a specific shift date.
    Now includes begin_check_in_before and allow_check_out_after buffers.
    
    For DAY shift (e.g., 7 AM - 7 PM with 60min before, 60min after):
        - Effective timing: 6 AM - 8 PM
        - Include checkins from shift_date between 6 AM and 8 PM
    
    For NIGHT shift (e.g., 7 PM - 6 AM with 60min before, 60min after):
        - Effective timing: 6 PM (shift_date) - 7 AM (next day)
        - Include checkins from shift_date >= 6 PM
        - Include checkins from next day <= 7 AM
    """
    filtered = []
    
    # Calculate effective start and end times with buffers
    effective_start_time = (datetime.datetime.combine(datetime.date.min, shift_start_time) - 
                           datetime.timedelta(minutes=begin_buffer_minutes)).time()
    effective_end_time = (datetime.datetime.combine(datetime.date.min, shift_end_time) + 
                         datetime.timedelta(minutes=end_buffer_minutes)).time()
    
    for checkin in checkins:
        checkin_datetime = get_datetime(checkin['time'])
        checkin_date = checkin_datetime.date()
        checkin_time = get_time(checkin_datetime)
        
        if is_night_shift:
            # Night shift: Evening of shift_date OR morning of next day (with buffers)
            if checkin_date == shift_date and checkin_time >= effective_start_time:
                filtered.append(checkin)
            elif checkin_date == (shift_date + datetime.timedelta(days=1)) and checkin_time <= effective_end_time:
                filtered.append(checkin)
        else:
            # Day shift: Only on shift_date within effective hours
            if checkin_date == shift_date:
                if effective_start_time <= effective_end_time:
                    # Normal case: effective times don't cross midnight
                    if effective_start_time <= checkin_time <= effective_end_time:
                        filtered.append(checkin)
                else:
                    # Edge case: effective times cross midnight (rare but possible)
                    if checkin_time >= effective_start_time or checkin_time <= effective_end_time:
                        filtered.append(checkin)
    
    return filtered


def calculate_attendance_for_shift(checkins, shift_doc, attendance_date):
    """Calculate attendance status and working hours"""
    if not checkins:
        # NO CHECKINS = ABSENT
        return {
            'status': 'Absent',
            'working_hours': 0,
            'late_entry': False,
            'early_exit': False,
            'in_time': None,
            'out_time': None
        }
    
    # Sort checkins by time
    sorted_checkins = sorted(checkins, key=lambda x: get_datetime(x['time']))
    
    # Get first and last checkin
    in_time = get_datetime(sorted_checkins[0]['time'])
    out_time = get_datetime(sorted_checkins[-1]['time'])
    
    # Calculate working hours
    time_diff_seconds = (out_time - in_time).total_seconds()
    total_hours = round(time_diff_seconds / 3600, 2)
    
    # Ensure reasonable hours
    if total_hours < 0:
        total_hours = 0
    elif total_hours > 24:
        total_hours = 24
    
    # Check late entry and early exit
    late_entry = False
    early_exit = False
    
    shift_start_time = get_time(shift_doc.start_time)
    shift_end_time = get_time(shift_doc.end_time)
    
    # Build shift start/end datetime
    is_night_shift = getattr(shift_doc, 'is_night_shift', False)
    
    if is_night_shift:
        shift_start_dt = datetime.datetime.combine(attendance_date, shift_start_time)
        shift_end_dt = datetime.datetime.combine(
            attendance_date + datetime.timedelta(days=1), 
            shift_end_time
        )
    else:
        shift_start_dt = datetime.datetime.combine(attendance_date, shift_start_time)
        shift_end_dt = datetime.datetime.combine(attendance_date, shift_end_time)
    
    # Check late entry
    if hasattr(shift_doc, 'enable_entry_grace_period') and shift_doc.enable_entry_grace_period:
        grace_period = shift_doc.late_entry_grace_period or 0
        if in_time > shift_start_dt + datetime.timedelta(minutes=grace_period):
            late_entry = True
    
    # Check early exit
    if hasattr(shift_doc, 'enable_exit_grace_period') and shift_doc.enable_exit_grace_period:
        grace_period = shift_doc.early_exit_grace_period or 0
        if out_time < shift_end_dt - datetime.timedelta(minutes=grace_period):
            early_exit = True
    
    # Determine status based on working hours
    status = "Present"
    
    if hasattr(shift_doc, 'working_hours_threshold_for_absent') and shift_doc.working_hours_threshold_for_absent:
        if total_hours < shift_doc.working_hours_threshold_for_absent:
            status = "Absent"
    
    if hasattr(shift_doc, 'working_hours_threshold_for_short_day') and shift_doc.working_hours_threshold_for_short_day:
        if total_hours < shift_doc.working_hours_threshold_for_short_day and status != "Absent":
            status = "Short Day"
    
    if hasattr(shift_doc, 'working_hours_threshold_for_half_day') and shift_doc.working_hours_threshold_for_half_day:
        if total_hours < shift_doc.working_hours_threshold_for_half_day and status not in ["Absent", "Short Day"]:
            status = "Half Day"
    
    if hasattr(shift_doc, 'working_hours_threshold_for_partially_present_day') and shift_doc.working_hours_threshold_for_partially_present_day:
        if total_hours < shift_doc.working_hours_threshold_for_partially_present_day and status not in ["Absent", "Short Day", "Half Day"]:
            status = "Partially Present"
    
    return {
        'status': status,
        'working_hours': total_hours,
        'late_entry': late_entry,
        'early_exit': early_exit,
        'in_time': in_time,
        'out_time': out_time
    }


def mark_or_update_attendance(employee, attendance_date, attendance_result, checkins, shift_name):
    """Mark or update attendance record"""
    try:
        # Check if attendance already exists
        existing_attendance = ducky.db.get_value(
            'Attendance',
            {
                'employee': employee,
                'attendance_date': attendance_date,
                'docstatus': 1
            },
            ['name', 'status', 'working_hours'],
            as_dict=True
        )
        
        checkin_names = [c['name'] for c in checkins] if checkins else []
        
        if existing_attendance:
            # Update existing attendance if status changed
            if (existing_attendance.status != attendance_result['status'] and 
                existing_attendance.status not in ['On Leave', 'Work From Home']):
                
                # Direct delete from database (bypass cancel)
                ducky.db.sql("DELETE FROM `tabAttendance` WHERE name = %s", (existing_attendance.name,))
                ducky.db.commit()
                
                # Create new attendance
                create_new_attendance(
                    employee, attendance_date, attendance_result, shift_name, checkin_names
                )
            else:
                # Just update checkin links (if any checkins exist)
                if checkin_names:
                    update_checkin_links(existing_attendance.name, checkin_names)
        else:
            # Create new attendance (even if Absent with no checkins)
            create_new_attendance(
                employee, attendance_date, attendance_result, shift_name, checkin_names
            )
            
    except Exception as e:
        ducky.log_error(f"Error marking attendance for {employee} on {attendance_date}: {str(e)}")
        raise


def create_new_attendance(employee, attendance_date, attendance_result, shift_name, checkin_names):
    """Create new attendance record"""
    employee_doc = ducky.get_cached_doc('Employee', employee)
    
    att_doc = ducky.get_doc({
        'doctype': 'Attendance',
        'employee': employee,
        'attendance_date': attendance_date,
        'status': attendance_result['status'],
        'working_hours': attendance_result['working_hours'],
        'late_entry': attendance_result['late_entry'],
        'early_exit': attendance_result['early_exit'],
        'in_time': attendance_result['in_time'],
        'out_time': attendance_result['out_time'],
        'shift': shift_name,
        'company': employee_doc.company
    })
    
    att_doc.insert(ignore_permissions=True)
    att_doc.submit()
    
    # Link checkins (if any exist)
    if checkin_names:
        update_checkin_links(att_doc.name, checkin_names)


def update_checkin_links(attendance_name, checkin_names):
    """Update checkin records with attendance link"""
    if checkin_names:
        ducky.db.sql(
            """UPDATE `tabEmployee Checkin`
            SET attendance = %s, skip_auto_attendance = 0
            WHERE name IN ({})""".format(','.join(['%s'] * len(checkin_names))),
            [attendance_name] + list(checkin_names)
        )
        ducky.db.commit()

