# Copyright (c) 2025, usman and contributors
# For license information, please see license.txt

import datetime
import re
import ducky
from ducky.model.document import Document
from ducky.utils import get_datetime, get_site_id, format_datetime, now_datetime, get_date_str, get_time, getdate
from hrms.hr.doctype.shift_assignment.shift_assignment import get_employee_shift


class AttendanceCorrectionShiftWise(Document):

    @ducky.whitelist()
    def correct_attendance(self):
        """Main method to initiate attendance correction"""
        try:
            # Validate before processing
            self.validate_correction_data()
            
            # Get safe company name
            company = self.get_company_name()
            attendance_queue = f"attendance_queue_{company}"
            
            # If no shift is specified, process all shifts
            if not self.shift:
                self._process_all_shifts(attendance_queue)
            else:
                self._process_single_shift(attendance_queue, self.shift)
            
            ducky.msgprint(ducky._("Attendance correction started successfully"))
        except Exception as e:
            ducky.log_error(f"Attendance Correction Error: {str(e)}")
            error_msg = str(e)
            if any(phrase in error_msg for phrase in ["Please Select", "should be before", "Cannot correct"]):
                ducky.throw(error_msg)
            raise

    def _process_all_shifts(self, attendance_queue):
        """Process attendance correction for all shifts"""
        try:
            shifts = ducky.db.get_all(
                "Shift Type", 
                filters={"enable_auto_attendance": 1},
                fields=["name"]
            )
            
            if not shifts:
                return {'status': 'info', 'message': 'No active shifts found'}
            
            job_ids = []
            failed_shifts = []
            
            for shift in shifts:
                try:
                    job_id = self._enqueue_shift_correction(attendance_queue, shift.name)
                    if job_id:
                        job_ids.append({'shift': shift.name, 'job_id': job_id})
                    else:
                        failed_shifts.append(shift.name)
                except Exception as shift_error:
                    ducky.log_error(f"Failed to enqueue correction for shift {shift.name}: {str(shift_error)}")
                    failed_shifts.append(shift.name)
            
            message_parts = []
            if job_ids:
                message_parts.append(f"Correction started for {len(job_ids)} shifts")
            if failed_shifts:
                message_parts.append(f"Failed for shifts: {', '.join(failed_shifts)}")
            
            return {
                'status': 'success',
                'processed_shifts': len(job_ids),
                'failed_shifts': len(failed_shifts),
                'message': '; '.join(message_parts)
            }
        except Exception as e:
            ducky.log_error(f"Error processing all shifts: {str(e)}")
            raise

    def _process_single_shift(self, attendance_queue, shift_name):
        """Process attendance correction for a single shift"""
        try:
            job_id = self._enqueue_shift_correction(attendance_queue, shift_name)
            
            if not job_id:
                # Fallback: run synchronously if async fails
                self.run_attendance_correction_sync(shift_name)
                return {
                    'status': 'success',
                    'job_id': 'sync_execution',
                    'shift': shift_name,
                    'message': 'Completed synchronously'
                }
            
            return {
                'status': 'success',
                'shift': shift_name,
                'job_id': job_id,
                'message': 'Started successfully'
            }
        except Exception as e:
            ducky.log_error(f"Error processing shift {shift_name}: {str(e)}")
            raise

    def _enqueue_shift_correction(self, attendance_queue, shift_name):
        """Enqueue attendance correction job for a specific shift"""
        try:
            from_date_str = get_date_str(self.from_date).replace('-', '') if self.from_date else ''
            to_date_str = get_date_str(self.to_date).replace('-', '') if self.to_date else ''
            
            job_name = "correct_attendance_{0}_{1}_{2}_{3}".format(
                ducky.scrub(shift_name),
                from_date_str,
                to_date_str,
                ducky.utils.now_datetime().strftime('%H%M%S')
            )
            
            job = ducky.enqueue_doc(
                doctype='Shift Type',
                method="correct_attendance_improved",
                name=shift_name,
                job_name=job_name,
                queue=attendance_queue,
                from_date=self.from_date,
                to_date=self.to_date,
                timeout=6000,
                event=None,
                is_async=True,
            )
            
            return job_name
        except Exception as e:
            ducky.log_error(f"Failed to enqueue: {str(e)}")
            return None

    def validate_correction_data(self):
        """Validate the correction data before processing"""
        if not self.from_date:
            ducky.throw(ducky._("Please select From Date"))
        
        if not self.to_date:
            ducky.throw(ducky._("Please select To Date"))
        
        if self.from_date > self.to_date:
            ducky.throw(ducky._("From Date should be before To Date"))
        
        # Check date range limit (31 days)
        date_diff = (getdate(self.to_date) - getdate(self.from_date)).days
        if date_diff > 31:
            ducky.throw(ducky._("Cannot correct attendance for more than 31 days at once"))

    def get_company_name(self):
        """Get safe company name for queue naming"""
        try:
            site_parts = get_site_id().split('.')
            if site_parts:
                company_search = re.search(r'(?:staging|test|dev|live)?-?(\w+)', site_parts[0])
                if company_search:
                    return company_search.group(1)
            
            default_company = ducky.db.get_single_value('Global Defaults', 'default_company')
            return ducky.scrub(default_company) if default_company else 'default'
        except:
            return 'default'
    
    def run_attendance_correction_sync(self, shift_name):
        """Run attendance correction synchronously as fallback"""
        try:
            shift_doc = ducky.get_doc('Shift Type', shift_name)
            shift_doc.correct_attendance_improved(
                from_date=self.from_date,
                to_date=self.to_date
            )
            ducky.msgprint(
                ducky._("Attendance correction completed successfully"),
                indicator='green'
            )
        except Exception as e:
            ducky.log_error(f"Sync correction failed: {str(e)}")
            raise

