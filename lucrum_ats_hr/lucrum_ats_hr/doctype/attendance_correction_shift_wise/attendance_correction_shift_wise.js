// Copyright (c) 2025, usman and contributors
// For license information, please see license.txt

ducky.ui.form.on('Attendance Correction Shift Wise', {
    refresh: function(frm) {
        frm.disable_save();
        frm.page.wrapper.find(".comment-box").hide();

        if (frm.doc.docstatus === 0) {
            // Start Correction button
            frm.add_custom_button(__('Start Correction'), function() {
                if ( frm.doc.from_date) {
                    let msg = `Start attendance correction for shift: <b>${frm.doc.shift}</b>`;
                    
                    if (frm.doc.from_date === frm.doc.to_date || !frm.doc.to_date) {
                        msg += `<br>Date: <b>${frm.doc.from_date}</b>`;
                    } else {
                        msg += `<br>From: <b>${frm.doc.from_date}</b> To: <b>${frm.doc.to_date}</b>`;
                    }

                    ducky.confirm(msg, () => {
                        frm.call('correct_attendance')
                            .then((response) => {
                                if (response && response.message) {
                                    console.log('Correction result:', response.message);
                                }
                                frm.refresh();
                            })
                            .catch((error) => {
                                console.error('Correction error:', error);
                            });
                    });
                } else {
                    ducky.msgprint({
                        title: __('Required Fields Missing'),
                        message: __('Please select Shift Type and From Date'),
                        indicator: 'red'
                    });
                }
            }, __('Actions')).addClass('btn-primary');

        }
    },

    from_date: function(frm) {
        if (frm.doc.from_date && !frm.doc.to_date) {
            frm.set_value('to_date', frm.doc.from_date);
        }
        if (!frm.doc.from_date && frm.doc.to_date) {
            frm.set_value('to_date', '');
        }
    },

    to_date: function(frm) {
        if (frm.doc.from_date && frm.doc.to_date) {
            let from_date = new Date(frm.doc.from_date);
            let to_date = new Date(frm.doc.to_date);

            if (to_date < from_date) {
                ducky.msgprint({
                    title: __('Invalid Date Range'),
                    message: __('To Date cannot be before From Date'),
                    indicator: 'red'
                });
                frm.set_value('to_date', frm.doc.from_date);
            }

            let diff_days = Math.ceil((to_date - from_date) / (1000 * 60 * 60 * 24));
            if (diff_days > 31) {
                ducky.msgprint({
                    title: __('Date Range Too Large'),
                    message: __('Cannot correct attendance for more than 31 days at once'),
                    indicator: 'orange'
                });
            }
        }
    },

    shift: function(frm) {
        if (frm.doc.shift) {
            frm.refresh_field('shift');
        }
    }
});
