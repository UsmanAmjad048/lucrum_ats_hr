// Copyright (c) 2025, usman and contributors
// For license information, please see license.txt

ducky.ui.form.on('Attendance Correction Shift Wise', {
    refresh: function(frm) {
        // Disable save and hide comment box
        frm.disable_save();
        frm.page.wrapper.find(".comment-box").hide();

        if (frm.doc.docstatus === 0) {
            // Start Correction button
            frm.add_custom_button(__('Start Correction'), function() {
                // Validate required fields
                if (!frm.doc.from_date) {
                    ducky.msgprint({
                        title: __('Required Fields Missing'),
                        message: __('Please select From Date'),
                        indicator: 'red'
                    });
                    return;
                }

                // Build confirmation message
                let msg = '';
                if (frm.doc.shift) {
                    msg = `Start attendance correction for shift: <b>${frm.doc.shift}</b>`;
                } else {
                    msg = `Start attendance correction for <b>ALL SHIFTS</b>`;
                }
                
                if (frm.doc.from_date === frm.doc.to_date || !frm.doc.to_date) {
                    msg += `<br>Date: <b>${frm.doc.from_date}</b>`;
                } else {
                    msg += `<br>From: <b>${frm.doc.from_date}</b> To: <b>${frm.doc.to_date}</b>`;
                }

                // Add warning for large date ranges
                if (frm.doc.from_date && frm.doc.to_date) {
                    let from = new Date(frm.doc.from_date);
                    let to = new Date(frm.doc.to_date);
                    let days = Math.ceil((to - from) / (1000 * 60 * 60 * 24));
                    
                    if (days > 7) {
                        msg += `<br><br><span style="color: orange;">⚠️ This will process ${days} days of data. This may take several minutes.</span>`;
                    }
                }

                msg += `<br><br>This will recalculate attendance based on:
                    <ul>
                        <li>Shift assignments (if set for specific dates)</li>
                        <li>Employee default shift (if no assignment)</li>
                        <li>Proper night shift vs day shift timing</li>
                        <li>Employee checkins during shift hours only</li>
                    </ul>`;

                ducky.confirm(msg, () => {
                    // Show progress indicator
                    ducky.show_progress(__('Starting Correction'), 30, 100, 'Please wait...');
                    
                    frm.call('correct_attendance')
                        .then((response) => {
                            ducky.hide_progress();
                            
                            if (response && response.message) {
                                console.log('Correction result:', response.message);
                                
                                // Show success message
                                ducky.msgprint({
                                    title: __('Correction Started'),
                                    message: __('Attendance correction has been queued. You will be notified when complete.'),
                                    indicator: 'green'
                                });
                            }
                            
                            frm.refresh();
                        })
                        .catch((error) => {
                            ducky.hide_progress();
                            console.error('Correction error:', error);
                            
                            // Show error message
                            let error_msg = error.message || 'An unknown error occurred';
                            ducky.msgprint({
                                title: __('Correction Failed'),
                                message: error_msg,
                                indicator: 'red'
                            });
                        });
                });
            }, __('Actions')).addClass('btn-primary');


        }

        // Add help text
        frm.set_intro(__('This tool corrects attendance by re-processing employee checkins based on shift assignments and timings. It properly handles both day and night shifts.'), 'blue');
    },

    from_date: function(frm) {
        // Auto-set to_date if not set
        if (frm.doc.from_date && !frm.doc.to_date) {
            frm.set_value('to_date', frm.doc.from_date);
        }
        
        // Clear to_date if from_date is cleared
        if (!frm.doc.from_date && frm.doc.to_date) {
            frm.set_value('to_date', '');
        }

        // Validate date range
        validate_date_range(frm);
    },

    to_date: function(frm) {
        validate_date_range(frm);
    },

    shift: function(frm) {
        if (frm.doc.shift) {
            // Fetch shift details and show info
            ducky.call({
                method: 'ducky.client.get',
                args: {
                    doctype: 'Shift Type',
                    name: frm.doc.shift
                },
                callback: function(r) {
                    if (r.message) {
                        let shift = r.message;
                        let shift_type = shift.is_night_shift ? 'Night Shift' : 'Day Shift';
                        let timing = `${shift.start_time} - ${shift.end_time}`;
                        
                        frm.set_intro(`
                            <b>${shift.name}</b><br>
                            Type: ${shift_type}<br>
                            Timing: ${timing}
                        `, 'blue');
                    }
                }
            });
        } else {
            frm.set_intro(__('Correction will run for ALL active shifts'), 'blue');
        }
    }
});

function validate_date_range(frm) {
    if (frm.doc.from_date && frm.doc.to_date) {
        let from_date = new Date(frm.doc.from_date);
        let to_date = new Date(frm.doc.to_date);

        // Check if to_date is before from_date
        if (to_date < from_date) {
            ducky.msgprint({
                title: __('Invalid Date Range'),
                message: __('To Date cannot be before From Date'),
                indicator: 'red'
            });
            frm.set_value('to_date', frm.doc.from_date);
            return false;
        }

        // Check if date range is too large
        let diff_days = Math.ceil((to_date - from_date) / (1000 * 60 * 60 * 24));
        
        if (diff_days > 31) {
            ducky.msgprint({
                title: __('Date Range Too Large'),
                message: __('Cannot correct attendance for more than 31 days at once. Please use a smaller date range.'),
                indicator: 'red'
            });
            
            // Auto-adjust to 31 days
            let new_to_date = new Date(from_date);
            new_to_date.setDate(new_to_date.getDate() + 31);
            frm.set_value('to_date', new_to_date.toISOString().split('T')[0]);
            return false;
        }

        // Show warning for large ranges
        if (diff_days > 7) {
            ducky.msgprint({
                title: __('Large Date Range'),
                message: __(`You are correcting ${diff_days} days of attendance. This may take several minutes to complete.`),
                indicator: 'orange'
            });
        }
    }
    
    return true;
}

