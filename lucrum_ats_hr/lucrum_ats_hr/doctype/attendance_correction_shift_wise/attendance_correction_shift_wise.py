# Copyright (c) 2025, usman and contributors
# For license information, please see license.txt



import datetime
import re

import ducky
from ducky.model.document import Document
from ducky.utils import get_datetime, get_site_id, format_datetime, now_datetime, get_date_str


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
            
            ducky.throw(ducky._("Attendance correction started successfully"))
        except Exception as e:
            # Log error for debugging
            ducky.log_error(f"Attendance Correction Error: {str(e)}")
            
            # Re-throw with user-friendly message for known errors
            error_msg = str(e)
            if any(phrase in error_msg for phrase in ["Please Select", "should be before", "Cannot correct", "similar attendance correction"]):
                ducky.throw(error_msg)

    def _process_all_shifts(self, attendance_queue):
        """Process attendance correction for all shifts"""
        try:
            # Get all active shifts
            shifts = ducky.db.get_all(
                "Shift Type", 
                filters={"enable_auto_attendance": 1},  # Only shifts with auto attendance enabled
                fields=["name"]
            )
            
            if not shifts:
                return {
                    'status': 'info',
                    'message': 'No active shifts found for attendance correction'
                }
            
            job_ids = []
            failed_shifts = []
            
            # Process each shift
            for shift in shifts:
                try:
                    job_id = self._enqueue_shift_correction(attendance_queue, shift.name)
                    if job_id:
                        job_ids.append({
                            'shift': shift.name,
                            'job_id': job_id
                        })
                    else:
                        failed_shifts.append(shift.name)
                        
                except Exception as shift_error:
                    ducky.log_error(f"Failed to enqueue correction for shift {shift.name}: {str(shift_error)}")
                    failed_shifts.append(shift.name)
            
            # Prepare response message
            message_parts = []
            if job_ids:
                message_parts.append(f"Attendance correction started for {len(job_ids)} shifts")
            
            if failed_shifts:
                message_parts.append(f"Failed to start correction for shifts: {', '.join(failed_shifts)}")
            
            
            return {
                'status': 'success',
                'processed_shifts': len(job_ids),
                'failed_shifts': len(failed_shifts),
                'job_details': job_ids,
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
                    'message': 'Attendance correction completed synchronously'
                }
            
            
            return {
                'status': 'success',
                'shift': shift_name,
                'job_id': job_id,
                'message': 'Attendance correction started successfully'
            }
            
        except Exception as e:
            ducky.log_error(f"Error processing shift {shift_name}: {str(e)}")
            raise

    def _enqueue_shift_correction(self, attendance_queue, shift_name):
        """Enqueue attendance correction job for a specific shift"""
        try:
            # Create unique job name to prevent duplicate jobs
            from_date_str = get_date_str(self.from_date).replace('-', '') if self.from_date else ''
            to_date_str = get_date_str(self.to_date).replace('-', '') if self.to_date else ''
            
            job_name = "correct_attendance_{0}_{1}_{2}_{3}".format(
                ducky.scrub(shift_name),
                from_date_str,
                to_date_str,
                ducky.utils.now_datetime().strftime('%H%M%S')  # Add timestamp for uniqueness
            )
            
            # Enqueue the correction job
            job = ducky.enqueue_doc(
                doctype='Shift Type',
                method="correct_attendance",
                name=shift_name,
                job_name=job_name,
                queue=attendance_queue,
                from_date=self.from_date,
                to_date=self.to_date,
                timeout=6000,
                event=None,
                is_async=True,
            )
            
            return  None
            
        except Exception as enqueue_error:
            ducky.log_error(f"Failed to enqueue attendance correction job for shift {shift_name}: {str(enqueue_error)}")
            return None



    def validate_correction_data(self):
        """Validate the correction data before processing"""
        if not self.from_date:
            ducky.throw(ducky._("Please select From Date"))
        
        if not self.to_date:
            ducky.throw(ducky._("Please select To Date"))
        
        if self.from_date > self.to_date:
            ducky.throw(ducky._("From Date should be before To Date"))
        



    def get_company_name(self):
        """Get safe company name for queue naming"""
        if hasattr(self, 'company') and self.company:
            return ducky.scrub(self.company)
        return "default"
    
    def run_attendance_correction_sync(self):
        """Run attendance correction synchronously as fallback"""
        try:
            shift_doc = ducky.get_doc('Shift Type', self.shift)
            shift_doc.correct_attendance(
                from_date=self.from_date,
                to_date=self.to_date
            )
            ducky.msgprint(
                ducky._("Attendance correction completed successfully"),
                indicator='green'
            )
        except Exception as sync_error:
            ducky.log_error(f"Synchronous attendance correction failed: {str(sync_error)}")
            raise
    
    def get_company_name(self):
        """Safely extract company name from site ID"""
        try:
            site_parts = get_site_id().split('.')
            if site_parts:
                company_search = re.search(r'(?:staging|test|dev|live)?-?(\w+)', site_parts[0])
                if company_search:
                    return company_search.group(1)
            
            # Fallback to default company
            try:
                default_company = ducky.db.get_single_value('Global Defaults', 'default_company')
                return default_company or 'default'
            except:
                return 'default'
                
        except (AttributeError, IndexError, Exception):
            return 'default'
    

import datetime
import ducky
from ducky.utils import get_date_str, get_site_id
import re

@ducky.whitelist()
def run_auto_attendance_correction_for_all_shifts():
    """
    Automatically run attendance correction for previous 3 days for all active shifts
    This function can be called by scheduler or manually
    """
    try:
        # Calculate date range (previous 3 days)
        today = datetime.datetime.now().date()
        from_date = today - datetime.timedelta(days=3)
        to_date = today - datetime.timedelta(days=1)  # Yesterday
        
        
        # Get all active shifts
        active_shifts = ducky.db.get_all(
            "Shift Type", 
            filters={"enable_auto_attendance": 1},  # Only shifts with auto attendance enabled
            fields=["name"]
        )
        
        if not active_shifts:
            return {
                'status': 'info',
                'message': 'No active shifts found for attendance correction'
            }
        
        correction_results = []
        
        for shift in active_shifts:
            try:
                result = create_attendance_correction_job(
                    shift_name=shift.name,
                    from_date=from_date,
                    to_date=to_date
                )
                correction_results.append({
                    'shift': shift.name,
                    'status': result['status'],
                    'message': result.get('message', '')
                })
                
            except Exception as shift_error:
                error_msg = f"Failed to process shift {shift.name}: {str(shift_error)}"
                correction_results.append({
                    'shift': shift.name,
                    'status': 'error',
                    'message': error_msg
                })
        
        # Log summary
        successful = len([r for r in correction_results if r['status'] == 'success'])
        total = len(correction_results)
        
        summary_message = f"Attendance correction completed: {successful}/{total} shifts processed successfully"
        
        return {
            'status': 'success',
            'message': summary_message,
            'details': correction_results,
            'date_range': {
                'from_date': str(from_date),
                'to_date': str(to_date)
            }
        }
        
    except Exception as e:
        error_msg = f"Auto attendance correction failed: {str(e)}"
        return {
            'status': 'error',
            'message': error_msg
        }

def create_attendance_correction_job(shift_name, from_date, to_date):
    """
    Create attendance correction job for a specific shift and date range
    """
    try:
        # Get safe company name for queue
        company = get_safe_company_name()
        attendance_queue = f"attendance_queue_{company}"
        
        # Create unique job name
        from_date_str = get_date_str(from_date).replace('-', '') if from_date else ''
        to_date_str = get_date_str(to_date).replace('-', '') if to_date else ''
        
        job_name = "auto_correct_attendance_{0}_{1}_{2}".format(
            ducky.scrub(shift_name),
            from_date_str,
            to_date_str
        )
        
        # Check if similar job is already running/queued

        
        # Enqueue the correction job
        job = ducky.enqueue_doc(
            doctype='Shift Type',
            method="correct_attendance",
            name=shift_name,
            job_name=job_name,
            queue=attendance_queue,
            from_date=from_date,
            to_date=to_date,
            timeout=6000,
            event=None,
            is_async=True,
        )
        
        return {
            'status': 'success',
            'message': f'Attendance correction job queued for shift {shift_name}',
            'job_id': job.id if hasattr(job, 'id') else 'unknown'
        }
        
    except Exception as e:
        # Try synchronous fallback for critical shifts
        try:
            run_sync_attendance_correction(shift_name, from_date, to_date)
            return {
                'status': 'success',
                'message': f'Attendance correction completed synchronously for shift {shift_name}'
            }
        except Exception as sync_error:
            raise Exception(f"Both async and sync correction failed: {str(e)}, {str(sync_error)}")

def run_sync_attendance_correction(shift_name, from_date, to_date):
    """
    Run attendance correction synchronously as fallback
    """
    shift_doc = ducky.get_doc('Shift Type', shift_name)
    shift_doc.correct_attendance(
        from_date=from_date,
        to_date=to_date
    )

def get_safe_company_name():
    """
    Safely extract company name from site ID
    """
    try:
        site_parts = get_site_id().split('.')
        if site_parts:
            company_search = re.search(r'(?:staging|test|dev|live)?-?(\w+)', site_parts[0])
            if company_search:
                return company_search.group(1)
        
        # Fallback to default company
        try:
            default_company = ducky.db.get_single_value('Global Defaults', 'default_company')
            return default_company or 'default'
        except:
            return 'default'
            
    except (AttributeError, IndexError, Exception):
        return 'default'


# Scheduler function - this can be added to your scheduler events
def scheduled_attendance_correction():
    """
    Function to be called by scheduler (e.g., daily at 5 AM)
    """
    try:
        result = run_auto_attendance_correction_for_all_shifts()
        
        # Log the result
        ducky.log_error("Attendance correction result:", result)
        
        # Optional: Send email notification to HR team
        # if result['status'] == 'success':
        #     send_attendance_correction_notification(result)
        
        return result
        
    except Exception as e:
        ducky.log_error(f"Scheduled attendance correction failed: {str(e)}")
        # Optional: Send error notification
        # send_error_notification(str(e))
        raise

# def send_attendance_correction_notification(result):
#     """
#     Send email notification about attendance correction results
#     """
#     try:
#         # Get HR users or system administrators
#         hr_users = ducky.db.get_all(
#             "User",
#             filters={
#                 "role_profile_name": ["in", ["HR Manager", "System Manager"]],
#                 "enabled": 1
#             },
#             fields=["email"]
#         )
        
#         if not hr_users:
#             return
#         ducky.log_error("hr_users",hr_users)
        
#         recipients = [user.email for user in hr_users]
        
#         # Prepare email content
#         successful = len([r for r in result['details'] if r['status'] == 'success'])
#         total = len(result['details'])
        
#         subject = f"Daily Attendance Correction Report - {result['date_range']['from_date']} to {result['date_range']['to_date']}"
        
#         message = f"""
#         <h3>Attendance Correction Summary</h3>
#         <p><strong>Date Range:</strong> {result['date_range']['from_date']} to {result['date_range']['to_date']}</p>
#         <p><strong>Status:</strong> {successful}/{total} shifts processed successfully</p>
        
#         <h4>Details:</h4>
#         <ul>
#         """
        
#         for detail in result['details']:
#             status_color = "green" if detail['status'] == 'success' else "red"
#             message += f'<li><span style="color: {status_color};">{detail["shift"]}</span>: {detail["message"]}</li>'
        
#         message += "</ul>"
        
#         # Send email (adjust based on your email system)
#         ducky.sendmail(
#             recipients=recipients,
#             subject=subject,
#             message=message,
#             header=["Attendance Correction Report"]
#         )
        
#     except Exception as e:
#         ducky.log_error(f"Failed to send attendance correction notification: {str(e)}")

# def send_error_notification(error_message):
#     """
#     Send error notification for failed attendance corrections
#     """
#     try:
#         # Implementation similar to above, but for errors
#         pass
#     except Exception as e:
#         ducky.log_error(f"Failed to send error notification: {str(e)}")

# Manual trigger function for testing
# @ducky.whitelist()
# def test_auto_attendance_correction():
#     """
#     Test function to manually trigger attendance correction
#     Can be called from desk or through API
#     """
#     result = run_auto_attendance_correction_for_all_shifts()
    
#     ducky.msgprint(
#         title="Attendance Correction Test",
#         msg=f"Result: {result['message']}",
#         indicator='green' if result['status'] == 'success' else 'red'
#     )
    
#     return result